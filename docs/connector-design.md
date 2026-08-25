# Connector Design Notes

Design rationale for the ingestion layer: the mock API, the connector base class, and
the test strategy.

Twenty tests pass with 91% coverage on `src/`, and `scripts/demo_fetch.py` exercises
every failure scenario against a live mock API — so the error handling is observable
rather than merely claimed.

---

## Files

```
mock_api/main.py            FastAPI service that misbehaves on purpose
src/connectors/base.py      Retry, backoff, pagination — written once
src/connectors/servicing.py Two concrete connectors + dedup
tests/test_connectors.py    20 tests, mostly failure paths
scripts/demo_fetch.py       Self-demonstrating run across all scenarios
requirements.txt            Pinned
pytest.ini                  Test config
```

## Running it

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# terminal 1
uvicorn mock_api.main:app --port 8000

# terminal 2
python -m scripts.demo_fetch
pytest -q --cov=src
```

Note `python -m scripts.demo_fetch`, not `python scripts/demo_fetch.py`. Running a file
directly puts *its* folder on the import path rather than the project root, so `src`
wouldn't be found. The `-m` form runs it as a module from the project root. This trips up
almost everyone learning Python and is worth understanding once rather than working around
repeatedly.

Verified output:

```
RATELIMIT  —  429s with Retry-After on pages 2 and 4.
  WARNING  retryable response, backing off
  WARNING  retryable response, backing off
  records=400  pages=4  retries=2  rate_limit_waits=2
  advance_rate parsed as: ['Decimal']

BAD CREDENTIAL (must fail fast, no retries)
  raised AuthenticationError on the first attempt, as intended
```

---

## Five design decisions

**1. Retryable and terminal failures are separated.** Only 429, 5xx, timeouts, and
connection errors retry. A 401 or 400 raises immediately. Retrying a bad credential five
times is five times the wrong answer, more slowly, while burning rate-limit budget and
delaying an error a human needs to see. `test_does_not_retry_authentication_failure` covers this and asserts `sleep` was never called.

**2. Backoff has jitter.** `random.uniform(0, capped)` rather than a fixed delay. Without
jitter, parallel workers all retry at the same instant and recreate the burst that caused
the rate limit. With it, they spread out.

**3. `Retry-After` wins over computed backoff.** When the server names a delay, use it.
Guessing shorter gets you throttled harder. `test_honours_retry_after_header` asserts the
exact sleep duration.

**4. There's a hard page cap.** An endless cursor is a bug, not a large dataset. Without
the cap it's an infinite loop against a metered API — an expensive thing to discover on a
Monday. The connector also stops if the server claims another page but returns no cursor.

**5. Money is `Decimal`, never `float`.** Binary floating point can't represent 0.1
exactly, and these values end up on investor statements. Coercion to `Decimal` happens once, at the parsing boundary.

---

---

## The schema drift scenario

The most interesting thing in the repo, because it's a real vendor failure mode.

`advance_rate` arrives as a float on early pages, then as the string `"0.7500"` from page
three onward — no notice, no version bump. Anything doing arithmetic on it breaks quietly.
The `_to_decimal` helper coerces both forms to `Decimal` and logs a warning on anything
genuinely unparseable, returning `None` rather than raising — one bad field shouldn't
destroy a 400-record batch.

`test_survives_type_drift_on_advance_rate` proves the connector handles it; the demo output
shows `advance_rate parsed as: ['Decimal']` under every scenario.

The judgment worth noting is *where* drift is absorbed: at the boundary, once, rather
than in every downstream query.

---
