"""Land raw source data into the warehouse.

Fetches from the mock API and writes to the raw schema. Two targets:

    python -m scripts.load_raw --target duckdb     # local dev / CI, no credentials
    python -m scripts.load_raw --target snowflake  # the real thing

The DuckDB target is what lets anyone clone this repo and build the whole
warehouse in one command, with no account and no signup. The Snowflake path is
the same code with a different connection.

Landing is deliberately dumb: it writes what the connector returned, with load
metadata, and transforms nothing. All modeling happens in dbt. Raw stays raw so
it can be rebuilt when parsing logic turns out to be wrong — which it will,
eventually, on some field nobody is thinking about today.
"""

from __future__ import annotations

import argparse
import logging
import sys
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from src.connectors.base import ConnectorConfig, ConnectorError
from src.connectors.servicing import (
    BorrowersConnector,
    FacilitiesConnector,
    TransactionsConnector,
    deduplicate,
)

logger = logging.getLogger(__name__)

BASE_URL = "http://localhost:8000"
TOKEN = "demo-token-abc123"
DUCKDB_PATH = "warehouse.duckdb"

# source table name -> (connector class, natural key, version column)
SOURCES: dict[str, tuple[type, tuple[str, ...], str | None]] = {
    "raw_borrowers": (BorrowersConnector, ("borrower_id",), "source_updated_at"),
    "raw_facilities": (FacilitiesConnector, ("facility_id",), "source_updated_at"),
    "raw_transactions": (TransactionsConnector, ("transaction_id",), None),
}


def _normalise(record: dict[str, Any], run_id: str, loaded_at: datetime) -> dict[str, Any]:
    """Add load metadata and convert Decimal to float for the DB driver.

    Decimal is right for parsing and arithmetic in Python; the warehouse holds
    these as DECIMAL columns and does its own exact arithmetic from there.
    """
    out = {
        k: (float(v) if isinstance(v, Decimal) else v)
        for k, v in record.items()
    }
    out["_load_run_id"] = run_id
    out["_loaded_at"] = loaded_at
    return out


# Raw table schemas, declared rather than inferred.
#
# Inference is convenient and it hides problems: a parser that silently starts
# emitting a different type produces a differently-typed column and the failure
# surfaces somewhere downstream. Declaring the schema means the load fails at the
# boundary, which is where you want to hear about it.
RAW_SCHEMAS: dict[str, dict[str, str]] = {
    "raw_borrowers": {
        "borrower_id": "VARCHAR", "borrower_name": "VARCHAR", "industry": "VARCHAR",
        "state": "VARCHAR", "risk_rating": "VARCHAR", "annual_revenue": "DECIMAL(18,2)",
        "relationship_start_date": "DATE", "is_active": "BOOLEAN",
        "source_updated_at": "TIMESTAMPTZ",
        "_load_run_id": "VARCHAR", "_loaded_at": "TIMESTAMPTZ",
    },
    "raw_facilities": {
        "facility_id": "VARCHAR", "borrower_id": "VARCHAR", "borrower_name": "VARCHAR",
        "commitment_amount": "DECIMAL(18,2)", "outstanding_principal": "DECIMAL(18,2)",
        "advance_rate": "DECIMAL(9,6)", "interest_rate_bps": "INTEGER",
        "origination_date": "DATE", "maturity_date": "DATE", "status": "VARCHAR",
        "collateral_type": "VARCHAR", "source_updated_at": "TIMESTAMPTZ",
        "undrawn_commitment": "DECIMAL(18,2)",
        "_load_run_id": "VARCHAR", "_loaded_at": "TIMESTAMPTZ",
    },
    "raw_transactions": {
        "transaction_id": "VARCHAR", "facility_id": "VARCHAR",
        "transaction_type": "VARCHAR", "amount": "DECIMAL(18,2)",
        "effective_date": "DATE", "posted_at": "TIMESTAMPTZ",
        "_load_run_id": "VARCHAR", "_loaded_at": "TIMESTAMPTZ",
    },
}


def load_duckdb(tables: dict[str, list[dict[str, Any]]], path: str) -> None:
    import duckdb  # imported here so the Snowflake path doesn't require it

    con = duckdb.connect(path)
    con.execute("CREATE SCHEMA IF NOT EXISTS raw")

    for name, rows in tables.items():
        if not rows:
            logger.warning("no rows for %s, skipping", name)
            continue

        schema = RAW_SCHEMAS[name]
        columns = list(schema)

        con.execute(f"DROP TABLE IF EXISTS raw.{name}")
        con.execute(
            f"CREATE TABLE raw.{name} ("
            + ", ".join(f"{col} {dtype}" for col, dtype in schema.items())
            + ")"
        )

        placeholders = ", ".join("?" for _ in columns)
        con.executemany(
            f"INSERT INTO raw.{name} VALUES ({placeholders})",
            [tuple(row.get(col) for col in columns) for row in rows],
        )

        count = con.execute(f"SELECT count(*) FROM raw.{name}").fetchone()[0]
        print(f"  raw.{name:<20} {count:>6} rows")

    con.close()


def load_snowflake(tables: dict[str, list[dict[str, Any]]]) -> None:
    """Not implemented in the public repo — it needs an account.

    The shape is: write newline-delimited JSON, PUT to an internal stage, then
    MERGE on the natural key so re-running is idempotent. See docs/adr/ for the
    reasoning behind landing raw before transforming.
    """
    raise NotImplementedError(
        "Snowflake loading requires credentials. Use --target duckdb to build locally."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Land raw source data.")
    parser.add_argument("--target", choices=["duckdb", "snowflake"], default="duckdb")
    parser.add_argument("--base-url", default=BASE_URL)
    parser.add_argument("--db-path", default=DUCKDB_PATH)
    parser.add_argument("--scenario", default="clean")
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="  %(levelname)-8s %(message)s")

    run_id = str(uuid.uuid4())
    loaded_at = datetime.now(timezone.utc)
    print(f"Load run {run_id}\n")

    tables: dict[str, list[dict[str, Any]]] = {}

    for table_name, (connector_cls, key_fields, version_field) in SOURCES.items():
        config = ConnectorConfig(
            base_url=args.base_url,
            api_token=TOKEN,
            page_size=200,
            backoff_base_seconds=0.5,
            scenario=args.scenario,
        )
        connector = connector_cls(config)

        try:
            records = connector.fetch_all()
        except ConnectorError as exc:
            print(f"  FAILED {table_name}: {type(exc).__name__}: {exc}")
            return 1

        # Dedup before landing. The fetch may overlap a previous window on
        # purpose; the warehouse should see one row per natural key per version.
        records = deduplicate(records, key_fields, version_field)
        tables[table_name] = [_normalise(r, run_id, loaded_at) for r in records]

        print(
            f"  fetched {table_name:<20} {len(records):>6} records "
            f"({connector.stats.pages_fetched} pages, {connector.stats.retries} retries)"
        )

    print()
    if args.target == "duckdb":
        load_duckdb(tables, args.db_path)
    else:
        load_snowflake(tables)

    print(f"\nDone. Now run:  dbt build")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
