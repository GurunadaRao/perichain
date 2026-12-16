# Work Log: Phase 1b (Business details and admin approval)

*   **Plan:** `docs/designs/paper-backend-plan.md`, Phase 1b
*   **Closed:** 2026-12-06
*   **Overall status: DONE.** Live PostgreSQL 16 and Redis. **303 passed, 0 failed** (Phase 1a ended at 288). `ruff` clean. `mypy src`: same 28 errors in 10 files as before, none new.

## Task log

| Task | Summary | Action required | Remarks | Status |
|---|---|---|---|---|
| Business profile | `BusinessProfile` entity: legal name, address, 6-digit PIN, state. Farmers give a land or FPO identifier; every other role gives a GSTIN (format-checked only, no government lookup). | None. | Invalid details are rejected before a submission is counted. | Done |
| Submit step | `POST /onboarding/designation`: only from `PHONE_VERIFIED`; up to 3 submissions; resubmission after rejection reuses the same profile row. | None. | A 4th attempt returns 409 `ONBOARDING_STEP_INVALID`. | Done |
| Admin review | `GET /admin/registrations` (oldest first, paged), `POST .../approve`, `POST .../reject` with a reason. Platform admin only (`REGISTRATION_REVIEW`). | Create the first admin with `create-admin`. | Rejection sends the user back to `PHONE_VERIFIED` with the reason visible in `/onboarding/status`. | Done |
| Approval is atomic | Application, user (`ACTIVE`, `KYC_VERIFIED`) and profile (`VERIFIED`) change in the request's single transaction. | None. | Verified live: also leaves other applicants untouched. | Done |
| Migration 0004 | `business_profiles` with RLS (tenant: own row; platform: read and update; no cross-tenant). `audit_events_insert` now also allows platform scope, so an admin's decision lands in the applicant's own hash chain. Still insert-only. | Run `alembic upgrade head`. | Downgrade restores the old policy and drops the table. Round trip passes. | Done |
| Tests | 13 new: 6 unit flow tests (incl. 3-submission limit, GSTIN vs land id, wrong-step 409), 2 live (privacy under RLS, atomic approval, audit chain contiguous), route matrix extended with an admin-action category. | None. | | Done |

## Notes

*   **Bug found by my own test:** approving an unsubmitted application returned 400 ("no business details") instead of 409, because the details check ran before the step check. Order swapped.
*   **Old tokens stay narrow:** after approval the applicant's existing token is still onboarding-scope; they log in again for a full one (tested).
*   **Not in this phase:** phone squatting fix (still your decision), file uploads (evidence is typed text only), geocoding (Phase 2).
*   **Plan deviation:** audit insert policy widened to platform scope (not in the plan text); needed for admin decisions to be recorded in the tenant's chain.
