"""Mock loan servicing API.

A deliberately badly-behaved REST API that serves synthetic private credit data.
It exists so the connector in src/connectors/ has something realistic to fail
against: cursor pagination, bearer auth, rate limiting, intermittent server
errors, and mid-stream schema drift.

Every portfolio project claims to "handle API errors." This one lets a reviewer
clone the repo and watch it happen.

Run it with:
    uvicorn mock_api.main:app --reload --port 8000

Then:
    curl -H "Authorization: Bearer demo-token-abc123" \
         "http://localhost:8000/v1/facilities?limit=25"
"""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse

app = FastAPI(
    title="Meridian Loan Servicing API (mock)",
    description="Synthetic private credit data with configurable misbehaviour.",
    version="1.0.0",
)

VALID_TOKEN = "demo-token-abc123"

# Fixed seed: the dataset is identical on every run, so tests and demos are
# reproducible. Randomness that changes between runs makes failures impossible
# to reason about.
SEED = 20260819

Scenario = Literal["clean", "flaky", "ratelimit", "drift", "slow"]


# --------------------------------------------------------------------------- #
# Synthetic data
# --------------------------------------------------------------------------- #

BORROWER_NAMES = [
    "Ridgeline Manufacturing", "Coastal Freight Systems", "Ambroise Foods",
    "Northgate Textiles", "Bayard Industrial Supply", "Coleman Metalworks",
    "Verity Packaging", "Harlow Distribution", "Sandoval Equipment",
    "Pinecrest Agricultural", "Thorne Logistics", "Willowbrook Plastics",
]

FACILITY_STATUSES = ["ACTIVE", "ACTIVE", "ACTIVE", "PAID_OFF", "DEFAULT", "FORBEARANCE"]
TXN_TYPES = ["DRAW", "REPAYMENT", "INTEREST_ACCRUAL", "FEE", "PRINCIPAL_PAYDOWN"]


def _build_dataset() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Generate the facility and transaction tables once, at import time.

    The transaction ledger is built to be COHERENT, not merely random: every
    facility opens with a draw, and no repayment can exceed the balance
    outstanding at that moment. Randomly-typed transactions produce negative
    balances, which is not a thing that happens in a loan book — and a warehouse
    built on incoherent data teaches you nothing, because every quality test
    fails for reasons that have nothing to do with your modelling.

    The reported `outstanding_principal` on each facility is derived from the
    ledger rather than generated independently, so the two agree and the
    reconciliation test passes.
    """
    rng = random.Random(SEED)
    facilities: list[dict[str, Any]] = []
    transactions: list[dict[str, Any]] = []

    origin = date(2023, 1, 1)

    for i in range(1, 401):
        borrower_idx = rng.randrange(len(BORROWER_NAMES))
        commitment = rng.randrange(2_000_000, 40_000_000, 250_000)
        advance_rate = round(rng.uniform(0.60, 0.90), 4)
        originated = origin + timedelta(days=rng.randrange(0, 900))
        facility_id = f"FAC-{i:05d}"

        # Opening draw: somewhere between a third and the full advance limit.
        balance = round(commitment * advance_rate * rng.uniform(0.35, 1.00), 2)
        ledger: list[dict[str, Any]] = [
            {
                "transaction_id": f"TXN-{i:05d}-000",
                "facility_id": facility_id,
                "transaction_type": "DRAW",
                "amount": balance,
                "effective_date": originated.isoformat(),
                "posted_at": datetime(
                    originated.year, originated.month, originated.day, 23, 0,
                    tzinfo=timezone.utc,
                ).isoformat(),
            }
        ]

        event_dates = sorted(
            originated + timedelta(days=rng.randrange(15, 800))
            for _ in range(rng.randrange(2, 11))
        )

        for j, eff in enumerate(event_dates, start=1):
            available = commitment * advance_rate - balance
            choices = ["INTEREST_ACCRUAL", "FEE"]
            if balance > 50_000:
                choices += ["REPAYMENT", "PRINCIPAL_PAYDOWN"]
            if available > 100_000:
                choices += ["DRAW"]

            txn_type = rng.choice(choices)

            if txn_type == "DRAW":
                amount = round(rng.uniform(50_000, min(available, 2_000_000)), 2)
                balance += amount
            elif txn_type in ("REPAYMENT", "PRINCIPAL_PAYDOWN"):
                # Bounded by what is actually outstanding. This is the constraint
                # that keeps the ledger coherent.
                amount = round(rng.uniform(25_000, min(balance, 1_500_000)), 2)
                balance -= amount
            else:
                amount = round(balance * rng.uniform(0.005, 0.03), 2)

            ledger.append(
                {
                    "transaction_id": f"TXN-{i:05d}-{j:03d}",
                    "facility_id": facility_id,
                    "transaction_type": txn_type,
                    "amount": amount,
                    "effective_date": eff.isoformat(),
                    "posted_at": datetime(
                        eff.year, eff.month, eff.day, 23, 0, tzinfo=timezone.utc
                    ).isoformat(),
                }
            )

        status = rng.choice(FACILITY_STATUSES)
        if status == "PAID_OFF":
            balance = 0.0

        # Deliberate defect: on ~3% of facilities the reported balance disagrees
        # with the ledger. Real source systems disagree with each other, and a
        # warehouse whose synthetic data is perfectly consistent cannot
        # demonstrate that it detects the disagreement. This is what the
        # RECON_LEDGER_BALANCE rule exists to catch.
        reported_balance = balance
        if status != "PAID_OFF" and rng.random() < 0.03:
            reported_balance = round(balance * rng.uniform(0.90, 1.10), 2)

        transactions.extend(ledger)
        facilities.append(
            {
                "facility_id": facility_id,
                "borrower_id": f"BOR-{borrower_idx + 1:04d}",
                "borrower_name": BORROWER_NAMES[borrower_idx],
                "commitment_amount": commitment,
                "outstanding_principal": round(reported_balance, 2),
                "advance_rate": advance_rate,
                "interest_rate_bps": rng.randrange(650, 1450, 25),
                "origination_date": originated.isoformat(),
                "maturity_date": (originated + timedelta(days=1095)).isoformat(),
                "status": status,
                "collateral_type": rng.choice(
                    ["RECEIVABLES", "INVENTORY", "EQUIPMENT", "MIXED"]
                ),
                "updated_at": datetime(2026, 8, 1, tzinfo=timezone.utc).isoformat(),
            }
        )

    transactions.sort(key=lambda t: t["transaction_id"])
    return facilities, transactions


FACILITIES, TRANSACTIONS = _build_dataset()


# --------------------------------------------------------------------------- #
# Misbehaviour
# --------------------------------------------------------------------------- #

def _check_auth(authorization: str | None) -> None:
    """Reject anything that isn't a well-formed bearer token we recognise.

    Note this raises 401, which the connector must NOT retry — retrying a bad
    credential just burns your rate limit budget and delays the real error.
    """
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing Authorization header")
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Malformed Authorization header")
    if authorization.removeprefix("Bearer ").strip() != VALID_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid token")


# Records which (scenario, endpoint, page) failures have already fired, so a
# failure happens ONCE and the client's retry then succeeds. Failing the same
# page on every attempt would only ever demonstrate give-up behaviour, never
# recovery — and recovery is the behaviour worth showing.
_TRIGGERED: set[tuple[str, str, int]] = set()


def _fire_once(scenario: Scenario, endpoint: str, page_index: int) -> bool:
    """True the first time this scenario/page combination is asked for."""
    key = (scenario, endpoint, page_index)
    if key in _TRIGGERED:
        return False
    _TRIGGERED.add(key)
    return True


def _maybe_misbehave(scenario: Scenario, endpoint: str, page_index: int) -> JSONResponse | None:
    """Return an error response when the active scenario calls for one.

    Deterministic by page index rather than random, so a test expecting a 429 on
    page 2 gets one every time. Flaky tests are worse than no tests.
    """
    if scenario == "ratelimit" and page_index in (1, 3) and _fire_once(scenario, endpoint, page_index):
        return JSONResponse(
            status_code=429,
            content={"error": "rate_limit_exceeded",
                     "message": "Too many requests. Slow down."},
            headers={"Retry-After": "1", "X-RateLimit-Remaining": "0"},
        )

    if scenario == "flaky" and page_index == 2 and _fire_once(scenario, endpoint, page_index):
        return JSONResponse(
            status_code=503,
            content={"error": "service_unavailable",
                     "message": "Upstream servicing core is unavailable."},
        )

    return None


def _apply_drift(record: dict[str, Any], scenario: Scenario, page_index: int) -> dict[str, Any]:
    """Change a field's type partway through the result set.

    A common and nasty vendor failure: `advance_rate` arrives as a float for
    months, then starts arriving as a string like "0.7500" with no notice and no
    version bump. Anything downstream doing arithmetic on it breaks quietly.
    This scenario exists so the connector can prove it survives that.
    """
    if scenario == "drift" and page_index >= 2:
        drifted = dict(record)
        if "advance_rate" in drifted:
            drifted["advance_rate"] = f"{drifted['advance_rate']:.4f}"
        return drifted
    return record


# --------------------------------------------------------------------------- #
# Pagination
# --------------------------------------------------------------------------- #

def _paginate(
    rows: list[dict[str, Any]],
    cursor: str | None,
    limit: int,
) -> tuple[list[dict[str, Any]], str | None, int]:
    """Cursor pagination over an ordered list.

    The cursor is just an offset encoded as a string. Real APIs use opaque
    tokens; the connector must treat it as opaque either way, which is the
    behaviour worth demonstrating.
    """
    try:
        offset = int(cursor) if cursor else 0
    except ValueError:
        raise HTTPException(status_code=400, detail="Malformed cursor") from None

    page = rows[offset: offset + limit]
    next_offset = offset + limit
    next_cursor = str(next_offset) if next_offset < len(rows) else None
    page_index = offset // limit if limit else 0
    return page, next_cursor, page_index


# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #

@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/_reset")
def reset_scenarios() -> dict[str, str]:
    """Clear the fired-failure record so a demo can be run again from clean."""
    _TRIGGERED.clear()
    return {"status": "reset"}


@app.get("/v1/facilities")
def list_facilities(
    authorization: str | None = Header(default=None),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    updated_since: str | None = Query(default=None),
    scenario: Scenario = Query(default="clean"),
) -> Any:
    """Credit facilities, newest first, cursor-paginated."""
    _check_auth(authorization)

    rows = FACILITIES
    if updated_since:
        rows = [r for r in rows if r["updated_at"] >= updated_since]

    page, next_cursor, page_index = _paginate(rows, cursor, limit)

    misbehaviour = _maybe_misbehave(scenario, "facilities", page_index)
    if misbehaviour is not None:
        return misbehaviour

    page = [_apply_drift(r, scenario, page_index) for r in page]

    return {
        "data": page,
        "page_info": {
            "has_next_page": next_cursor is not None,
            "next_cursor": next_cursor,
            "total_count": len(rows),
        },
    }


@app.get("/v1/transactions")
def list_transactions(
    authorization: str | None = Header(default=None),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    scenario: Scenario = Query(default="clean"),
) -> Any:
    """Facility-level transactions, cursor-paginated."""
    _check_auth(authorization)

    page, next_cursor, page_index = _paginate(TRANSACTIONS, cursor, limit)

    misbehaviour = _maybe_misbehave(scenario, "transactions", page_index)
    if misbehaviour is not None:
        return misbehaviour

    return {
        "data": page,
        "page_info": {
            "has_next_page": next_cursor is not None,
            "next_cursor": next_cursor,
            "total_count": len(TRANSACTIONS),
        },
    }


# --------------------------------------------------------------------------- #
# Borrowers
# --------------------------------------------------------------------------- #

def _build_borrowers() -> list[dict[str, Any]]:
    """Borrower master records.

    Risk rating and financial metrics change over time, which is what makes this
    a slowly changing dimension rather than a static lookup.
    """
    rng = random.Random(SEED + 1)
    borrowers = []
    for idx, name in enumerate(BORROWER_NAMES, start=1):
        borrowers.append(
            {
                "borrower_id": f"BOR-{idx:04d}",
                "borrower_name": name,
                "industry": rng.choice(
                    ["MANUFACTURING", "LOGISTICS", "FOOD_BEVERAGE",
                     "TEXTILES", "DISTRIBUTION", "AGRICULTURE"]
                ),
                "state": rng.choice(["SC", "NC", "GA", "TN", "VA", "FL", "TX"]),
                "risk_rating": rng.choice(["1", "2", "3", "3", "4", "5"]),
                "annual_revenue": rng.randrange(15_000_000, 250_000_000, 500_000),
                "relationship_start_date": (
                    date(2021, 1, 1) + timedelta(days=rng.randrange(0, 1400))
                ).isoformat(),
                "is_active": rng.random() > 0.12,
                "updated_at": datetime(2026, 8, 1, tzinfo=timezone.utc).isoformat(),
            }
        )
    return borrowers


BORROWERS = _build_borrowers()


@app.get("/v1/borrowers")
def list_borrowers(
    authorization: str | None = Header(default=None),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    scenario: Scenario = Query(default="clean"),
) -> Any:
    """Borrower master data, cursor-paginated."""
    _check_auth(authorization)

    page, next_cursor, page_index = _paginate(BORROWERS, cursor, limit)

    misbehaviour = _maybe_misbehave(scenario, "borrowers", page_index)
    if misbehaviour is not None:
        return misbehaviour

    return {
        "data": page,
        "page_info": {
            "has_next_page": next_cursor is not None,
            "next_cursor": next_cursor,
            "total_count": len(BORROWERS),
        },
    }
