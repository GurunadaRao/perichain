# Work Log: Phase 6 (In-app notifications)

*   **Design:** `docs/designs/notifications.md`
*   **Closed:** 2026-12-09
*   **Overall status: DONE.** Live PostgreSQL 16 and Redis. **431 passed** in one full run, run alone. `ruff` clean. `mypy`: 28 errors, none new.

## What was built (migration `0011_notifications`)

*   `GET /notifications`: other parties' contract and shipment events that concern the caller, newest first, offset-paged, each with an unread flag and a plain-language text.
*   `GET /notifications/unread-count`, `POST /notifications/read`: one read marker per tenant (`notification_cursors`, forced row-level security, own row only).
*   `GET /notifications/pending`: what needs the caller now, derived from current state: answer an offer or counter-offer, approve an amendment, inspect a delivery (with its deadline), a shipment assigned to you, confirm payment. An item leaves when the action is taken.
*   Nothing is stored per notification: the feed reads `contract_events` and `shipment_events`, so it cannot disagree with the audit chain and needs no cross-tenant write. Three indexes serve the feed.
*   New permission `NOTIFICATIONS_MANAGE`, held by every business role, carriers included.

Covered by `tests/integration/test_notifications_integration.py` (4 tests): negotiation and amendment, delivery to settlement with an outside carrier, a dispute and its resolution, and a suspended business reading its inbox. The role matrix lists the four routes; the RLS introspection and migration round-trip tests include the new table.

## Deviations from the design

*   A carrier cannot read the contract, so it also hears of a shipment's DISPUTED, DISPUTE_CLOSED and CANCELLED from the shipment's own events. Buyer and seller hear of those from the contract, so they are not repeated for them.
*   A carrier is never shown a contract id: it is null in the feed and in the pending list.
*   Actions by the platform admin appear as `PLATFORM`, with the text "The platform ...".
*   The design doc was updated to match.

## Known gaps

*   Nobody is pushed anything: a client has to poll. Email and a worker are Phase 6b.
*   The feed and pending list settle lapsed inspection windows for the caller, but a window that lapses for someone who does not read stays open. This needs the worker.
*   Notification text is generic by design, because event payloads (such as a dispute reason) are not shown to the other party.
*   The platform admin holds the permission (it holds every permission) but the design gives it no inbox. Its feed is expected to be empty; no test covers this.
*   `mypy` still reports 28 errors in 10 files, the same as before Phase 5.

## Action required

*   Run `alembic upgrade head` (needs `APP_ENV` set, for example `APP_ENV=local`).
