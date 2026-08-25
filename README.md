# Private Credit Data Warehouse

A production-shaped data platform for a mid-market private credit manager: API ingestion,
dimensional modeling, automated data quality, and governed AI analysis — built end to end
on synthetic data.

Built as a learning project. All data is synthetic; no real firm's data or systems are
represented.

---

## The problem

A private credit manager runs on five disconnected systems — a fund administration
platform, a loan servicing system, a CRM, a project tracker, and spreadsheets. Reporting is
assembled by hand each month. There is no reconciliation between the servicing system and
the fund administrator, so discrepancies surface when someone notices a number looks wrong,
which is usually after it has reached an investor.

This project builds the single reconciled source of truth that fixes that: borrowers,
facilities, positions, transactions, and investors in one governed warehouse, refreshed
daily, with quality checks that surface errors before people do.

---

## Architecture

```
Source APIs ──▶ Raw landing (object storage) ──▶ Warehouse ──▶ Marts ──▶ BI / AI agents
                     immutable, replayable         staging      star schema
```

The reasoning behind this shape — and why not a lakehouse — is written up in
[ADR 001: Architecture Recommendation](docs/adr/001-architecture-recommendation.md).

---

## What's here

| Component | Status |
|---|---|
| Mock loan servicing API (deliberately unreliable) | ✅ |
| Python connectors — retry, backoff, pagination, drift handling | ✅ |
| Test suite — failure paths, idempotency | ✅ |
| Raw landing tier | 🚧 |
| dbt star schema | 🚧 |
| Data quality framework | 🚧 |
| RBAC and lineage | 🚧 |
| AI analysis with work-product logging | 🚧 |

---

## Running it

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# terminal 1 — the mock API
uvicorn mock_api.main:app --port 8000

# terminal 2 — watch the connector handle rate limits, outages, and schema drift
python -m scripts.demo_fetch

pytest -q --cov=src
```

The mock API misbehaves on purpose — 429s with `Retry-After`, intermittent 503s, and a
field whose type changes partway through the result set. The demo runs the connector
against each scenario so the error handling is observable rather than merely claimed.

---

## Design decisions

**Retryable and terminal failures are separated.** Only 429, 5xx, timeouts, and connection
errors are retried. A 401 or 400 raises immediately — retrying a bad credential wastes
rate-limit budget and delays an error a human needs to see.

**Backoff has jitter.** Without it, parallel workers retry in lockstep and recreate the
burst that caused the rate limit.

**Money is `Decimal`, never `float`.** These values end up on investor statements.

**Loads are idempotent.** Merge on a natural key, with an overlapping watermark window to
absorb late-arriving and clock-skewed records. Running twice produces the same result as
running once.

**Vendor schema drift is absorbed at the boundary.** A field arriving as a string where a
number used to be is coerced and logged once during parsing, not left to break arithmetic
three transformations downstream.

Further decisions are recorded in [`docs/adr/`](docs/adr/).

---

## Documentation

- [ADR 001 — Architecture recommendation](docs/adr/001-architecture-recommendation.md)
- [Connector design notes](CONNECTOR_GUIDE.md)
- Data dictionary — *coming with the modeling layer*

---

## What I'd do differently at scale

*(To be written once the modeling layer is in — the honest version, not the aspirational
one.)*
