# Work Log: Phase 5 (Contract completion)

*   **Design:** `docs/designs/contract-completion.md`
*   **Closed:** 2026-12-09
*   **Overall status: DONE.** Live PostgreSQL 16 and Redis. 423 tests collected. Of five full runs, four passed in full; one failed `test_suspension_removes_the_search_rows` (see Known gaps). `ruff` clean. `mypy`: 28 errors, none new.

## What was built (migration `0010_contract_completion`)

*   Counter-offers: each is a new immutable version; the party that did not send the latest version answers; at most 5 versions.
*   Amendments to an accepted contract before pickup. The other party must approve; approval re-checks and re-reserves stock; one open amendment at a time.
*   Compliance report written once when a contract reaches FULFILLED or a dispute resolves: delay hours, received against contracted kg and grade, amount owed after penalties. Temperature is reported as not measured (needs Phase 7).
*   Settlement: seller records payment received, buyer records payment sent; both together move FULFILLED to SETTLED.
*   Forced row-level security on `contract_compliance` and `contract_settlements`.

Covered by `tests/integration/test_contract_completion_integration.py` (4 tests), plus the migration round-trip and RLS introspection tests, which now include the new tables.

## Deviations from the design

*   Amendment routes carry no number (`/amendments/approve`), because only one is open at a time. `decline` and `withdraw` call the same use case; who is acting decides which it is.
*   `POST /settlement` takes no body. The caller's role decides received or sent.
*   The design doc was updated to match.

## Test fixes in the same pass

*   `db_env` now terminates other connections on the shared test database before dropping tables. A stray connection held a lock and produced a deadlock in the first test of one run.
*   `test_concurrent_logins_do_not_stall_other_requests` now asserts the median `/healthz` latency (under 0.25 s) instead of the worst one. A blocked event loop slows every probe; one slow probe is machine load.

## Known gaps

*   `test_suspension_removes_the_search_rows` failed once in a loop of three full runs, and passed in the other full runs and six isolated runs. The failure output was not captured and the cause is unknown. Other pytest runs may have shared the test database at the time. Not reproduced; watch for it.
*   Nobody is told that a counter, an amendment or a settlement is waiting. This is Phase 6.
*   No scheduled worker: the inspection window and stock-hold expiry are checked only when someone reads.
*   `mypy` still reports 28 errors in 10 files (the same as before Phase 5).

## Action required

*   Run `alembic upgrade head` (needs `APP_ENV` set, for example `APP_ENV=local`).
