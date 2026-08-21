"""Base REST API client: authentication, retry, backoff, and pagination.

Source-specific connectors subclass APIConnector and supply an endpoint and a
record parser. Everything hard — deciding what to retry, how long to wait, when
to give up, how to walk a cursor — lives here and is written once.

Design notes worth defending in a review:

* Retryable and non-retryable failures are separated explicitly. Retrying a 401
  or a 400 wastes rate-limit budget and delays a real error that a human needs
  to see. Only 429, 5xx, timeouts, and connection errors are retried.
* `Retry-After` is honoured when the server sends it. Ignoring it is how you get
  your credentials throttled harder.
* Backoff is exponential with jitter. Without jitter, parallel workers retry in
  lockstep and re-create the burst that caused the rate limit.
* Pagination is a generator, so a caller can process page one while page two is
  still in flight from the caller's perspective, and memory stays flat over a
  large result set.
* There is a hard page cap. An infinite pagination loop against a metered API is
  an expensive bug to discover on a Monday.
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, Iterator

import requests

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Exceptions
# --------------------------------------------------------------------------- #

class ConnectorError(Exception):
    """Base for everything this module raises."""


class AuthenticationError(ConnectorError):
    """Credentials missing, malformed, or rejected. Never retried."""


class ClientRequestError(ConnectorError):
    """A 4xx that is our fault — bad parameters, malformed cursor. Never retried."""


class RateLimitError(ConnectorError):
    """429. Retried, honouring Retry-After when present."""


class ServerError(ConnectorError):
    """5xx. Retried."""


class MaxRetriesExceeded(ConnectorError):
    """Retries exhausted without success."""


class PaginationLimitExceeded(ConnectorError):
    """The page cap tripped — almost always a cursor bug, not a huge dataset."""


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class ConnectorConfig:
    """Connector settings.

    Frozen so configuration cannot be mutated halfway through a run, which makes
    a failure reproducible from the config alone.
    """

    base_url: str
    api_token: str
    timeout_seconds: float = 30.0
    max_retries: int = 5
    backoff_base_seconds: float = 1.0
    backoff_max_seconds: float = 60.0
    page_size: int = 100
    max_pages: int = 1000
    scenario: str | None = None  # test hook for the mock API

    def __post_init__(self) -> None:
        if not self.base_url:
            raise ValueError("base_url is required")
        if not self.api_token:
            raise ValueError("api_token is required")
        if self.max_retries < 0:
            raise ValueError("max_retries cannot be negative")


@dataclass
class FetchStats:
    """Per-run counters. Logged at the end and useful in the pipeline run log."""

    pages_fetched: int = 0
    records_fetched: int = 0
    retries: int = 0
    rate_limit_waits: int = 0
    errors: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #

class APIConnector:
    """HTTP client with retry and cursor pagination.

    Subclasses set `endpoint` and implement `parse_record`.
    """

    endpoint: str = ""

    def __init__(self, config: ConnectorConfig, session: requests.Session | None = None):
        self.config = config
        self.stats = FetchStats()
        # Injecting the session makes the class testable without monkeypatching
        # the requests module, and lets a caller supply a pre-configured session.
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {config.api_token}",
                "Accept": "application/json",
                "User-Agent": "private-credit-warehouse/1.0",
            }
        )

    # -- to be supplied by subclasses --------------------------------------- #

    def parse_record(self, raw: dict[str, Any]) -> dict[str, Any]:
        """Normalise one API record. Default is pass-through."""
        return raw

    # -- retry policy -------------------------------------------------------- #

    @staticmethod
    def _classify(response: requests.Response) -> type[ConnectorError] | None:
        """Map a status code to an exception class, or None when it succeeded."""
        status = response.status_code
        if status < 400:
            return None
        if status in (401, 403):
            return AuthenticationError
        if status == 429:
            return RateLimitError
        if 400 <= status < 500:
            return ClientRequestError
        return ServerError

    def _backoff_seconds(self, attempt: int, retry_after: str | None) -> float:
        """Exponential backoff with full jitter, unless the server named a delay."""
        if retry_after:
            try:
                return min(float(retry_after), self.config.backoff_max_seconds)
            except ValueError:
                pass  # header was an HTTP-date; fall through to computed backoff

        raw = self.config.backoff_base_seconds * (2 ** attempt)
        capped = min(raw, self.config.backoff_max_seconds)
        return random.uniform(0, capped)

    # -- single request ------------------------------------------------------ #

    def _request(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        """One GET, with retries. Returns the decoded JSON body."""
        last_error: Exception | None = None

        for attempt in range(self.config.max_retries + 1):
            try:
                response = self.session.get(
                    url, params=params, timeout=self.config.timeout_seconds
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                # Transport-level failures are retryable: nothing tells us the
                # request was actually processed.
                last_error = exc
                self.stats.retries += 1
                delay = self._backoff_seconds(attempt, None)
                logger.warning(
                    "transport error, retrying",
                    extra={"attempt": attempt, "delay": round(delay, 2), "error": str(exc)},
                )
                time.sleep(delay)
                continue

            error_class = self._classify(response)

            if error_class is None:
                return response.json()

            detail = response.text[:300]

            # Terminal: a human has to fix these, so fail fast and loudly.
            if error_class in (AuthenticationError, ClientRequestError):
                logger.error(
                    "non-retryable response",
                    extra={"status": response.status_code, "detail": detail},
                )
                raise error_class(f"HTTP {response.status_code}: {detail}")

            # Retryable: 429 and 5xx.
            last_error = error_class(f"HTTP {response.status_code}: {detail}")
            self.stats.retries += 1
            if error_class is RateLimitError:
                self.stats.rate_limit_waits += 1

            delay = self._backoff_seconds(attempt, response.headers.get("Retry-After"))
            logger.warning(
                "retryable response, backing off",
                extra={
                    "status": response.status_code,
                    "attempt": attempt,
                    "delay": round(delay, 2),
                },
            )
            time.sleep(delay)

        raise MaxRetriesExceeded(
            f"Gave up after {self.config.max_retries} retries. Last error: {last_error}"
        ) from last_error

    # -- pagination ---------------------------------------------------------- #

    def fetch_pages(self, **query: Any) -> Iterator[list[dict[str, Any]]]:
        """Yield pages of parsed records until the cursor is exhausted."""
        url = f"{self.config.base_url.rstrip('/')}{self.endpoint}"
        cursor: str | None = None
        pages = 0

        while True:
            if pages >= self.config.max_pages:
                raise PaginationLimitExceeded(
                    f"Stopped at {pages} pages. Check the cursor logic before raising the cap."
                )

            params: dict[str, Any] = {"limit": self.config.page_size, **query}
            if cursor:
                params["cursor"] = cursor
            if self.config.scenario:
                params["scenario"] = self.config.scenario

            body = self._request(url, params)

            records = [self.parse_record(r) for r in body.get("data", [])]
            pages += 1
            self.stats.pages_fetched = pages
            self.stats.records_fetched += len(records)

            logger.info(
                "page fetched",
                extra={"page": pages, "records": len(records),
                       "total": self.stats.records_fetched},
            )

            yield records

            page_info = body.get("page_info", {})
            if not page_info.get("has_next_page"):
                return
            cursor = page_info.get("next_cursor")
            if not cursor:
                # Server said there's more but gave us nothing to ask with.
                # Stopping is correct; looping forever is not.
                logger.warning("has_next_page was true but next_cursor was empty; stopping")
                return

    def fetch_all(self, **query: Any) -> list[dict[str, Any]]:
        """Collect every page into one list. Only for result sets that fit in memory."""
        return [record for page in self.fetch_pages(**query) for record in page]
