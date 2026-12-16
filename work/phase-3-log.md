# Work Log: Phase 3 (Contracts across two tenants)

*   **Plan:** `docs/designs/paper-backend-plan.md`, Phase 3
*   **Closed:** 2026-12-07
*   **Overall status: DONE.** Live PostgreSQL 16 and Redis. **360 of 361 passed, 0 skipped**; the one failure is the load-sensitive timing test below. `ruff` clean. `mypy`: 28 errors, none new.

## What was verified

The code and migration `0006_contracts` were written on 2026-12-06. This pass ran them live and read the migration, use cases, inventory lock, event log and router against the plan. No source changes were needed.

Covered by `tests/integration/test_contracts_integration.py` (6 tests) and `tests/unit/test_contract_aggregate_tenants.py`: buyer-led and seller-led flows, outsider gets 404 on every route, party columns are immutable, forged events and versions are refused, repeated accept reserves once, insufficient stock returns 409 and changes nothing, concurrent accept and cancel keeps the chain intact.

## Deviations from the plan

*   No `tests/acceptance/test_at_contract_cross_tenant.py`, and AT-001 was not rewritten. Acceptance tests run on in-memory adapters and contracts only have a PostgreSQL implementation. The buyer, seller and outsider cases are in the integration test.
*   The buyer may set a reservation to `RELEASED` (extra RLS policy and trigger), so a buyer's reject or cancel frees stock without writing the seller's listing.

## Known gaps

*   After a buyer rejects or cancels, the seller's public search row shows the stock as held until the seller next reads or changes a listing.
*   "Only the non-initiator accepts" is enforced in the use case, not in the database (as planned).
*   `test_concurrent_logins_do_not_stall_other_requests` is flaky: `/healthz` took 0.99 s against a 0.5 s bound in 1 of 3 isolated runs. Login code is unchanged by this phase.

## Action required

*   Run `alembic upgrade head` on the development database.
*   Create the first admin with `python -m perichain.cli create-admin`.
*   Commit the working tree.
