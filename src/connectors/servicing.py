"""Loan servicing connectors.

Two concrete connectors over the shared base. Each one supplies an endpoint and
a record parser; all retry, backoff, and pagination behaviour is inherited.

The parsers are where schema drift is absorbed. A vendor changing `advance_rate`
from a float to a string should be a logged warning here, not an exception three
transformations downstream where nobody can tell what caused it.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from .base import APIConnector

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Coercion helpers
# --------------------------------------------------------------------------- #

def _to_decimal(value: Any, field_name: str) -> Decimal | None:
    """Coerce to Decimal, tolerating the string-vs-number drift vendors inflict.

    Decimal rather than float: these are money and rate values, and binary
    floating point is the wrong representation for anything that ends up on an
    investor statement.
    """
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        logger.warning("could not coerce to decimal", extra={"field": field_name, "value": value})
        return None


def _to_date(value: Any, field_name: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        logger.warning("could not parse date", extra={"field": field_name, "value": value})
        return None


def _to_timestamp(value: Any, field_name: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        logger.warning("could not parse timestamp", extra={"field": field_name, "value": value})
        return None


# --------------------------------------------------------------------------- #
# Connectors
# --------------------------------------------------------------------------- #

class FacilitiesConnector(APIConnector):
    """Credit facilities — the loan agreements themselves."""

    endpoint = "/v1/facilities"

    def parse_record(self, raw: dict[str, Any]) -> dict[str, Any]:
        commitment = _to_decimal(raw.get("commitment_amount"), "commitment_amount")
        outstanding = _to_decimal(raw.get("outstanding_principal"), "outstanding_principal")

        parsed = {
            "facility_id": raw.get("facility_id"),
            "borrower_id": raw.get("borrower_id"),
            "borrower_name": raw.get("borrower_name"),
            "commitment_amount": commitment,
            "outstanding_principal": outstanding,
            # Handles the drift scenario: float on early pages, string later.
            "advance_rate": _to_decimal(raw.get("advance_rate"), "advance_rate"),
            "interest_rate_bps": raw.get("interest_rate_bps"),
            "origination_date": _to_date(raw.get("origination_date"), "origination_date"),
            "maturity_date": _to_date(raw.get("maturity_date"), "maturity_date"),
            "status": raw.get("status"),
            "collateral_type": raw.get("collateral_type"),
            "source_updated_at": _to_timestamp(raw.get("updated_at"), "updated_at"),
        }

        # A derived field the warehouse wants and the API does not provide.
        # Computed once, at the boundary, rather than in every downstream query.
        if commitment and outstanding is not None:
            parsed["undrawn_commitment"] = commitment - outstanding

        return parsed


class TransactionsConnector(APIConnector):
    """Facility-level transactions: draws, repayments, interest, fees."""

    endpoint = "/v1/transactions"

    def parse_record(self, raw: dict[str, Any]) -> dict[str, Any]:
        return {
            "transaction_id": raw.get("transaction_id"),
            "facility_id": raw.get("facility_id"),
            "transaction_type": raw.get("transaction_type"),
            "amount": _to_decimal(raw.get("amount"), "amount"),
            "effective_date": _to_date(raw.get("effective_date"), "effective_date"),
            "posted_at": _to_timestamp(raw.get("posted_at"), "posted_at"),
        }


# --------------------------------------------------------------------------- #
# Deduplication
# --------------------------------------------------------------------------- #

def deduplicate(
    records: list[dict[str, Any]],
    key_fields: tuple[str, ...],
    version_field: str | None = None,
) -> list[dict[str, Any]]:
    """Collapse to one record per key, keeping the latest version.

    Overlapping watermark windows deliberately re-read records already seen, so
    duplicates are expected rather than exceptional — the overlap is what absorbs
    late-arriving and clock-skewed rows. Dropping them here keeps the loader
    simple and makes the whole fetch idempotent: running it twice produces the
    same output as running it once.
    """
    latest: dict[tuple[Any, ...], dict[str, Any]] = {}

    for record in records:
        key = tuple(record.get(f) for f in key_fields)

        if key not in latest:
            latest[key] = record
            continue

        if version_field is None:
            continue  # first write wins

        incoming = record.get(version_field)
        existing = latest[key].get(version_field)
        if incoming is not None and (existing is None or incoming > existing):
            latest[key] = record

    dropped = len(records) - len(latest)
    if dropped:
        logger.info("deduplicated records", extra={"dropped": dropped, "kept": len(latest)})

    return list(latest.values())


class BorrowersConnector(APIConnector):
    """Borrower master data.

    Risk rating, revenue, and active status change over time, which is what makes
    this a slowly changing dimension rather than a static lookup.
    """

    endpoint = "/v1/borrowers"

    def parse_record(self, raw: dict[str, Any]) -> dict[str, Any]:
        return {
            "borrower_id": raw.get("borrower_id"),
            "borrower_name": raw.get("borrower_name"),
            "industry": raw.get("industry"),
            "state": raw.get("state"),
            "risk_rating": raw.get("risk_rating"),
            "annual_revenue": _to_decimal(raw.get("annual_revenue"), "annual_revenue"),
            "relationship_start_date": _to_date(
                raw.get("relationship_start_date"), "relationship_start_date"
            ),
            "is_active": bool(raw.get("is_active")),
            "source_updated_at": _to_timestamp(raw.get("updated_at"), "updated_at"),
        }
