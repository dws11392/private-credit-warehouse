"""Tests for the API connector.

Most portfolio projects test the happy path. The interesting tests here are the
failure paths — that retries fire on 429 and 5xx, that they do NOT fire on 401
or 400, that the client gives up rather than looping forever, and that fetching
twice produces the same result.

`time.sleep` is patched throughout so the suite runs in milliseconds instead of
waiting out real backoff delays.
"""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import patch

import pytest
import requests
import responses

from src.connectors.base import (
    AuthenticationError,
    ClientRequestError,
    ConnectorConfig,
    MaxRetriesExceeded,
    PaginationLimitExceeded,
)
from src.connectors.servicing import FacilitiesConnector, deduplicate

BASE_URL = "https://api.example.test"
FACILITIES_URL = f"{BASE_URL}/v1/facilities"


@pytest.fixture(autouse=True)
def no_sleep():
    """Backoff still happens; we just don't wait for it."""
    with patch("src.connectors.base.time.sleep") as mock_sleep:
        yield mock_sleep


@pytest.fixture
def config() -> ConnectorConfig:
    return ConnectorConfig(
        base_url=BASE_URL,
        api_token="test-token",
        max_retries=3,
        backoff_base_seconds=0.01,
        page_size=2,
    )


def _page(records, next_cursor=None):
    return {
        "data": records,
        "page_info": {
            "has_next_page": next_cursor is not None,
            "next_cursor": next_cursor,
        },
    }


def _facility(fid: str, advance_rate=0.75):
    return {
        "facility_id": fid,
        "borrower_id": "BOR-0001",
        "borrower_name": "Ridgeline Manufacturing",
        "commitment_amount": 5_000_000,
        "outstanding_principal": 3_200_000,
        "advance_rate": advance_rate,
        "interest_rate_bps": 950,
        "origination_date": "2024-03-15",
        "maturity_date": "2027-03-15",
        "status": "ACTIVE",
        "collateral_type": "RECEIVABLES",
        "updated_at": "2026-08-01T00:00:00+00:00",
    }


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

def test_config_rejects_missing_token():
    with pytest.raises(ValueError, match="api_token"):
        ConnectorConfig(base_url=BASE_URL, api_token="")


def test_config_rejects_negative_retries():
    with pytest.raises(ValueError, match="max_retries"):
        ConnectorConfig(base_url=BASE_URL, api_token="t", max_retries=-1)


# --------------------------------------------------------------------------- #
# Pagination
# --------------------------------------------------------------------------- #

@responses.activate
def test_pagination_walks_every_page(config):
    responses.add(responses.GET, FACILITIES_URL,
                  json=_page([_facility("FAC-1"), _facility("FAC-2")], next_cursor="2"))
    responses.add(responses.GET, FACILITIES_URL,
                  json=_page([_facility("FAC-3")], next_cursor=None))

    records = FacilitiesConnector(config).fetch_all()

    assert [r["facility_id"] for r in records] == ["FAC-1", "FAC-2", "FAC-3"]
    assert len(responses.calls) == 2


@responses.activate
def test_pagination_sends_cursor_on_subsequent_requests(config):
    responses.add(responses.GET, FACILITIES_URL,
                  json=_page([_facility("FAC-1")], next_cursor="abc123"))
    responses.add(responses.GET, FACILITIES_URL,
                  json=_page([_facility("FAC-2")], next_cursor=None))

    FacilitiesConnector(config).fetch_all()

    assert "cursor" not in responses.calls[0].request.url
    assert "cursor=abc123" in responses.calls[1].request.url


@responses.activate
def test_pagination_stops_when_cursor_is_missing_despite_has_next(config):
    """Defensive: a server claiming more pages but sending no cursor must not loop."""
    responses.add(
        responses.GET, FACILITIES_URL,
        json={"data": [_facility("FAC-1")],
              "page_info": {"has_next_page": True, "next_cursor": None}},
    )

    records = FacilitiesConnector(config).fetch_all()

    assert len(records) == 1
    assert len(responses.calls) == 1


@responses.activate
def test_page_cap_raises_rather_than_looping_forever(config):
    """An endless cursor is a bug. Fail loudly instead of billing indefinitely."""
    responses.add(responses.GET, FACILITIES_URL,
                  json=_page([_facility("FAC-1")], next_cursor="always-more"))

    capped = ConnectorConfig(
        base_url=BASE_URL, api_token="t", max_pages=5, backoff_base_seconds=0.01
    )

    with pytest.raises(PaginationLimitExceeded):
        FacilitiesConnector(capped).fetch_all()


# --------------------------------------------------------------------------- #
# Retry behaviour — the important half
# --------------------------------------------------------------------------- #

@responses.activate
def test_retries_on_rate_limit_then_succeeds(config, no_sleep):
    responses.add(responses.GET, FACILITIES_URL, status=429,
                  json={"error": "rate_limit_exceeded"}, headers={"Retry-After": "2"})
    responses.add(responses.GET, FACILITIES_URL,
                  json=_page([_facility("FAC-1")], next_cursor=None))

    connector = FacilitiesConnector(config)
    records = connector.fetch_all()

    assert len(records) == 1
    assert connector.stats.retries == 1
    assert connector.stats.rate_limit_waits == 1


@responses.activate
def test_honours_retry_after_header(config, no_sleep):
    responses.add(responses.GET, FACILITIES_URL, status=429,
                  json={}, headers={"Retry-After": "7"})
    responses.add(responses.GET, FACILITIES_URL,
                  json=_page([_facility("FAC-1")], next_cursor=None))

    FacilitiesConnector(config).fetch_all()

    # The server named a delay; we waited exactly that long rather than guessing.
    assert no_sleep.call_args_list[0].args[0] == 7.0


@responses.activate
def test_retries_on_server_error(config):
    responses.add(responses.GET, FACILITIES_URL, status=503, json={"error": "unavailable"})
    responses.add(responses.GET, FACILITIES_URL,
                  json=_page([_facility("FAC-1")], next_cursor=None))

    connector = FacilitiesConnector(config)
    assert len(connector.fetch_all()) == 1
    assert connector.stats.retries == 1


@responses.activate
def test_gives_up_after_max_retries(config):
    for _ in range(config.max_retries + 1):
        responses.add(responses.GET, FACILITIES_URL, status=503, json={})

    with pytest.raises(MaxRetriesExceeded):
        FacilitiesConnector(config).fetch_all()

    assert len(responses.calls) == config.max_retries + 1


@responses.activate
def test_does_not_retry_authentication_failure(config, no_sleep):
    """A bad token retried five times is five times the wrong answer, slower."""
    responses.add(responses.GET, FACILITIES_URL, status=401, json={"error": "invalid token"})

    with pytest.raises(AuthenticationError):
        FacilitiesConnector(config).fetch_all()

    assert len(responses.calls) == 1
    no_sleep.assert_not_called()


@responses.activate
def test_does_not_retry_bad_request(config, no_sleep):
    responses.add(responses.GET, FACILITIES_URL, status=400, json={"error": "malformed cursor"})

    with pytest.raises(ClientRequestError):
        FacilitiesConnector(config).fetch_all()

    assert len(responses.calls) == 1
    no_sleep.assert_not_called()


@responses.activate
def test_retries_on_connection_error(config):
    responses.add(
        responses.GET, FACILITIES_URL,
        body=requests.ConnectionError("connection dropped mid-request"),
    )
    responses.add(responses.GET, FACILITIES_URL,
                  json=_page([_facility("FAC-1")], next_cursor=None))

    connector = FacilitiesConnector(config)
    assert len(connector.fetch_all()) == 1
    assert connector.stats.retries == 1


# --------------------------------------------------------------------------- #
# Parsing and schema drift
# --------------------------------------------------------------------------- #

@responses.activate
def test_parses_money_as_decimal_not_float(config):
    responses.add(responses.GET, FACILITIES_URL,
                  json=_page([_facility("FAC-1")], next_cursor=None))

    record = FacilitiesConnector(config).fetch_all()[0]

    assert isinstance(record["commitment_amount"], Decimal)
    assert record["commitment_amount"] == Decimal("5000000")


@responses.activate
def test_survives_type_drift_on_advance_rate(config):
    """The vendor starts sending a string where a float used to be."""
    responses.add(responses.GET, FACILITIES_URL,
                  json=_page([_facility("FAC-1", advance_rate=0.75)], next_cursor="1"))
    responses.add(responses.GET, FACILITIES_URL,
                  json=_page([_facility("FAC-2", advance_rate="0.7500")], next_cursor=None))

    records = FacilitiesConnector(config).fetch_all()

    assert records[0]["advance_rate"] == Decimal("0.75")
    assert records[1]["advance_rate"] == Decimal("0.7500")
    assert all(isinstance(r["advance_rate"], Decimal) for r in records)


@responses.activate
def test_unparseable_value_becomes_null_rather_than_crashing(config):
    bad = _facility("FAC-1", advance_rate="not-a-number")
    responses.add(responses.GET, FACILITIES_URL, json=_page([bad], next_cursor=None))

    record = FacilitiesConnector(config).fetch_all()[0]

    assert record["advance_rate"] is None
    assert record["facility_id"] == "FAC-1"  # the rest of the record survives


@responses.activate
def test_computes_undrawn_commitment(config):
    responses.add(responses.GET, FACILITIES_URL,
                  json=_page([_facility("FAC-1")], next_cursor=None))

    record = FacilitiesConnector(config).fetch_all()[0]

    assert record["undrawn_commitment"] == Decimal("1800000")


# --------------------------------------------------------------------------- #
# Idempotency
# --------------------------------------------------------------------------- #

@responses.activate
def test_fetching_twice_yields_identical_results(config):
    """Re-running must be safe. This is the question every interviewer asks."""
    for _ in range(2):
        responses.add(responses.GET, FACILITIES_URL,
                      json=_page([_facility("FAC-1"), _facility("FAC-2")], next_cursor=None))

    first = FacilitiesConnector(config).fetch_all()
    second = FacilitiesConnector(config).fetch_all()

    assert first == second


def test_deduplicate_keeps_latest_version():
    """Overlapping watermark windows re-read records on purpose; dedup absorbs them."""
    records = [
        {"facility_id": "FAC-1", "status": "ACTIVE", "source_updated_at": "2026-08-01"},
        {"facility_id": "FAC-1", "status": "PAID_OFF", "source_updated_at": "2026-08-05"},
        {"facility_id": "FAC-2", "status": "ACTIVE", "source_updated_at": "2026-08-01"},
    ]

    result = deduplicate(records, key_fields=("facility_id",),
                         version_field="source_updated_at")

    assert len(result) == 2
    fac1 = next(r for r in result if r["facility_id"] == "FAC-1")
    assert fac1["status"] == "PAID_OFF"


def test_deduplicate_is_idempotent():
    records = [
        {"facility_id": "FAC-1", "source_updated_at": "2026-08-01"},
        {"facility_id": "FAC-1", "source_updated_at": "2026-08-01"},
    ]

    once = deduplicate(records, ("facility_id",), "source_updated_at")
    twice = deduplicate(once, ("facility_id",), "source_updated_at")

    assert once == twice
    assert len(once) == 1
