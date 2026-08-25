# Data Model — Design Notes

**57 dbt nodes build clean**, 20 connector tests pass, and the whole
thing runs on DuckDB with no account and no credentials.

```
Done. PASS=57 WARN=0 ERROR=0 SKIP=0
```

---

## Run it

```powershell
# terminal 1
uvicorn mock_api.main:app --port 8000

# terminal 2
python -m scripts.load_raw --target duckdb
cd dbt
dbt build
dbt docs generate && dbt docs serve
```

Three commands from clone to a fully built warehouse with a browsable lineage graph. That
property — **a reviewer can run it** — is worth more than any individual model in here.

The same models run against Snowflake by changing one block in `profiles.yml`. Nothing in
the SQL is DuckDB-specific except `dim_date`'s `range()` call, which becomes a
`GENERATOR`/`SEQ4` spine on Snowflake.

---

## What got built

```
staging (views)              intermediate (views)              marts (tables)
─────────────────            ────────────────────              ──────────────
stg_borrowers          ┐                                       dim_date         3,286
stg_facilities         ├──▶  int_facility_running_balance  ──▶  dim_borrower        12
stg_transactions       ┘     int_borrower_exposure              dim_facility       400
                                                                fct_loan_transaction      2,771
snapshots (SCD2)                                                fct_facility_daily      347,396
────────────────                                                fct_data_quality_exception  37
snap_borrower
snap_facility
```

**37 tests**: uniqueness, not-null, accepted values, referential integrity across facts and
dimensions, source freshness, plus three singular tests written by hand.

---

## Seven design decisions

### 1. Grain is declared on every model

Every model's YAML says "**Grain: one row per X**" in bold. Everything else follows from
grain — what can join to what, which aggregations are valid, where duplicates come from.
Stating the grain up front is what keeps joins and aggregations honest.

### 2. Two fact tables, two different kinds

`fct_loan_transaction` is a **transaction fact**: one row per event, added to and never
revised.

`fct_facility_daily` is a **periodic snapshot fact**: one row per facility per day, whether
or not anything happened. 400 facilities become 347,396 rows, and that's correct — the
whole point is the days with no activity.

These are different kinds of fact table in the Kimball sense, and this warehouse needs both.

### 3. Point-in-time reporting is reconstructed, not read

The source API reports a *current* balance. It cannot tell you what the balance was on 31
March. `fct_facility_daily` rebuilds it from the transaction ledger with a cumulative sum
over an ordered partition, carrying the last known balance across quiet days.

That's the model that answers the question every investor statement and every regulator
asks — and the one a current-state-only source system cannot.

### 4. Snapshots use `check`, not `timestamp`

The source updates `updated_at` on every export whether or not anything changed. A
timestamp strategy would create a new dimension version every single day, filling the
table with meaningless rows.

`check_cols` records a version only when something we actually care about moved — a status
transition, a rate reset, a commitment increase. 
Note also what `snap_facility` deliberately does **not** track: `outstanding_principal`
changes with every transaction and belongs in the fact table, not as a dimension version.

### 5. Sign convention is encoded once

`stg_transactions` computes `principal_delta` — draws positive, repayments negative —
right at the staging layer. Every downstream query inherits it.

Leaving each query to remember that a paydown decreases principal is the most common source
of wrong balances in loan data. Encode it once, at the boundary, and test it: the singular
test `assert_running_balance_never_negative` exists precisely to catch a sign error.

### 6. Exceptions are a mart, not a test failure

dbt tests fail the build. Business-rule exceptions shouldn't. A facility 3% over its advance
rate needs to appear on someone's queue tomorrow morning — it should not stop the warehouse
refreshing tonight.

`fct_data_quality_exception` unions five rules, each with severity and an owning team.
Adding a rule means adding a CTE and a line to the union: deliberately boring, because an
exception framework nobody can extend without help stops getting extended.

The most important rule is `RECON_LEDGER_BALANCE` — does the transaction ledger agree with
the balance the source system reports? Disagreement means one of two systems is wrong about
how much money is owed, which is the single most valuable thing this warehouse detects.

### 7. Weighted averages, not simple ones

`sum(rate * commitment) / sum(commitment)`, not `avg(rate)`. A simple mean lets a small
facility at a high rate distort the reported yield of a portfolio.

---

## A note on the synthetic data

The first build failed with **186,707 rows** returned by
`assert_running_balance_never_negative`. The synthetic generator was picking transaction
types at random, so repayments regularly exceeded what was outstanding and balances went
negative — which is not a thing that happens in a loan book.

**The test was right; the data was wrong.** The fix was to make the generator produce a
coherent ledger: every facility opens with a draw, and no repayment can exceed the balance
outstanding at that moment.

Weakening the assertion would have made the build pass and the warehouse wrong.

A second deliberate touch: ~3% of facilities now have a reported balance that disagrees
with their ledger, injected on purpose. Real source systems disagree with each other, and a
warehouse built on perfectly consistent synthetic data cannot demonstrate that it detects
disagreement. That's what makes `RECON_LEDGER_BALANCE` fire on 14 facilities instead of
zero.

---

## The SQL worth pointing at

| Where | Technique |
|---|---|
| `int_facility_running_balance` | Cumulative window sum, `lag()`, ranked recency |
| `fct_facility_daily` | Date spine join + balance carry-forward |
| `int_borrower_exposure` | Window over the whole portfolio for concentration % |
| `analyses/vintage_cohort_performance` | Cohort aggregation with a portfolio-wide benchmark |
| `dim_facility` | Vintage bucketing, maturity aging, utilisation |
| `macros/surrogate_key.sql` | Null-safe, collision-safe hash keys |

The cohort analysis lives in `analyses/` rather than `models/` — dbt compiles it but doesn't
materialise it, which is the right home for exploratory SQL that belongs in version control
without being part of the warehouse. 

---

## Notes for the Snowflake target

Portable as written, with three exceptions:

1. **`dim_date`** uses DuckDB's `range()`. On Snowflake:
   `select dateadd(day, seq4(), '2021-01-01') from table(generator(rowcount => 3286))`
2. **`datediff`** argument order differs slightly between engines — verify against your
   version.
3. **`delete+insert`** incremental strategy works on both; `merge` is more idiomatic on
   Snowflake and is a one-word config change.

Keeping both targets working is worth the small effort: DuckDB makes the repo runnable by
anyone in CI, Snowflake is what the job description asks for.

---
