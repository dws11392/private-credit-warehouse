"""Demo: run the connector against the mock API under each failure scenario.

This is the file that makes the repo self-demonstrating. A reviewer starts the
mock API, runs this, and watches retries, backoff, and schema-drift handling
actually happen — rather than reading a claim that they were implemented.

    # terminal 1
    uvicorn mock_api.main:app --port 8000

    # terminal 2
    python -m scripts.demo_fetch
"""

from __future__ import annotations

import logging
import sys

import requests

from src.connectors.base import ConnectorConfig, ConnectorError
from src.connectors.servicing import FacilitiesConnector, deduplicate

BASE_URL = "http://localhost:8000"
TOKEN = "demo-token-abc123"

SCENARIOS = {
    "clean": "Baseline — no injected failures.",
    "ratelimit": "429s with Retry-After on pages 2 and 4.",
    "flaky": "503 from the upstream servicing core on page 3.",
    "drift": "advance_rate changes from float to string mid-run.",
}

logging.basicConfig(
    level=logging.INFO,
    format="  %(levelname)-8s %(message)s",
    stream=sys.stdout,
)


def run(scenario: str, description: str) -> None:
    print(f"\n{'=' * 70}\n{scenario.upper()}  —  {description}\n{'=' * 70}")

    config = ConnectorConfig(
        base_url=BASE_URL,
        api_token=TOKEN,
        page_size=100,
        backoff_base_seconds=0.5,
        scenario=scenario,
    )
    connector = FacilitiesConnector(config)

    try:
        records = connector.fetch_all()
    except ConnectorError as exc:
        print(f"  FAILED: {type(exc).__name__}: {exc}")
        return

    stats = connector.stats
    rate_types = sorted({type(r["advance_rate"]).__name__ for r in records})

    print(
        f"\n  records={len(records)}  pages={stats.pages_fetched}  "
        f"retries={stats.retries}  rate_limit_waits={stats.rate_limit_waits}"
    )
    print(f"  advance_rate parsed as: {rate_types}  <- one type regardless of what arrived")


def main() -> int:
    try:
        requests.get(f"{BASE_URL}/health", timeout=3).raise_for_status()
    except requests.RequestException:
        print(f"Mock API is not running at {BASE_URL}.")
        print("Start it first:  uvicorn mock_api.main:app --port 8000")
        return 1

    requests.post(f"{BASE_URL}/v1/_reset", timeout=3)

    for scenario, description in SCENARIOS.items():
        run(scenario, description)

    # Idempotency: two identical runs must produce identical output.
    print(f"\n{'=' * 70}\nIDEMPOTENCY\n{'=' * 70}")
    config = ConnectorConfig(base_url=BASE_URL, api_token=TOKEN, page_size=200)
    first = FacilitiesConnector(config).fetch_all()
    second = FacilitiesConnector(config).fetch_all()
    merged = deduplicate(first + second, ("facility_id",), "source_updated_at")

    print(f"\n  two runs identical: {first == second}")
    print(f"  {len(first)} + {len(second)} records deduplicated to {len(merged)}")

    # A bad credential must fail immediately, not retry.
    print(f"\n{'=' * 70}\nBAD CREDENTIAL (must fail fast, no retries)\n{'=' * 70}")
    try:
        FacilitiesConnector(
            ConnectorConfig(base_url=BASE_URL, api_token="wrong-token")
        ).fetch_all()
    except ConnectorError as exc:
        print(f"\n  raised {type(exc).__name__} on the first attempt, as intended")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
