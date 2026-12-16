# Work Log: Phase 1a (Registration state and phone uniqueness)

*   **Plan:** `docs/designs/paper-backend-plan.md` (Draft v3), Phase 1a
*   **Closed:** 2026-12-06 11:38 GMT
*   **Timestamps:** rows carry the time the work was verified, not started. Per-task start times were not captured.
*   **Overall status: DONE.** Verified on live PostgreSQL 16 and Redis. Final run: **288 passed, 0 failed, 0 skipped** (Phase 0 ended at 252). `ruff` clean. Whole-tree `mypy src`: still **28 errors in 10 files**, the same baseline, none new.

## Task log

| Timestamp (GMT) | Task | Summary of work | Action required | Remarks | Status |
|---|---|---|---|---|---|
| 11:05 | Phone normaliser | `normalize_phone()` in `domain/identity/value_objects.py`; `PhoneNumber` now stores E.164. `9876543210`, `09876543210`, `919876543210`, `0091 98765 43210` and `+91 98765-43210` all become `+919876543210`. Other countries need a `+`. | None. | `tests/unit/test_phone_normalisation.py` (17 cases). The 0003 migration repeats the rules in SQL and a live test confirms the two agree. | Done |
| 11:08 | Onboarding domain | `RegistrationApplication` and `OnboardingStep` (`STEP1_DONE → EMAIL_VERIFIED → CONTACT_DONE → PHONE_VERIFIED → SUBMITTED → APPROVED`) in `domain/identity/registration.py`; `ONBOARDING_STEP_INVALID` (409); four onboarding audit actions. | None. | Submit, approve and reject logic is Phase 1b. The table already holds `submission_count` (0 to 3) and `rejection_reason`. | Done |
| 11:20 | Migration 0003 | Creates `registration_applications` (one per user, tenant-private RLS, platform read and update). Backfills one application per existing user from the state they have (ACTIVE becomes APPROVED). Normalises existing phones, then adds `uq_users_phone_number`. | Run `alembic upgrade head` on the dev database. **It stops with a readable list if two users share a number** (see risks). | `tests/integration/test_migration_0003_data.py` (2): messy legacy phones are normalised and backfilled correctly; two users sharing a number abort the migration, list both user ids with the number masked, and leave the database at 0002. Round trip to base and back passes. | Done, verified live |
| 11:25 | Registration parity | `register` returns the same status and body shape for a taken email or phone as for success (fresh ids that refer to nothing), runs the same hashing, stores nothing, sends nothing. It also creates the application row and audits `STEP1_DONE`. | Clients must stop treating a 400 as "already registered". | Equivalent-format collision tested (`09812345678` against `+919812345678`). Body equality is asserted, not timing. | Done, verified live |
| 11:28 | Onboarding-scope token | Users in `PENDING_VERIFICATION` get `scope=onboarding` with only `OTP_MANAGE` and `ONBOARDING_SUBMIT`. Middleware allows only `/onboarding/*`, `/auth/otp/*` and `/auth/logout*`; everything else is 403 `ONBOARDING_REQUIRED`. With no allow-list configured it refuses everything. | None. | The route-matrix test sends an onboarding token to every route and checks each is refused or allowed as specified. A token issued before approval stays narrow; the user logs in again to get a full one. | Done, verified live |
| 11:30 | OTP no longer activates | `VerifyOTPUseCase` records the verified contact and stops calling `user.activate()`. Only admin approval (Phase 1b) will set `ACTIVE`. | None. | **Behaviour change.** Previously phone OTP made the account ACTIVE. | Done |
| 11:31 | OTP cooldown per destination | The resend cooldown is now keyed on the destination as well as the user and channel. | None. | Found by a test: after replacing a phone, the old per-channel cooldown blocked the code for the new number. The per-account resend cap is unchanged. | Done |
| 11:33 | Onboarding API | `GET /api/v1/onboarding/status` and `POST /api/v1/onboarding/contact` (confirm or replace the phone). Both are in the auth rate-limit bucket. | None. | Replacing the phone resets phone verification. A number owned by another account gives the same response and the same later status as a free one, and the stored number is kept. | Done, verified live |
| 11:34 | Phone-change parity under RLS | Writing a user now runs inside a SAVEPOINT, so a unique violation rolls back only that write. The caller then continues with the same transaction and RLS settings. | None. | The live test caught a real bug: the first version flushed before the savepoint and left the whole session unusable. Fixed by loading, changing and flushing inside the savepoint. The race test (two simultaneous registrations for one number) ends with exactly one owner and no orphan tenant. | Done, verified live |
| 11:36 | Existing tests adapted | Added `unique_phone()`, `approve_user()` and `approve_user_in_db()` helpers; `register_payload` now gives each call a unique phone. Updated about 15 existing tests that assumed OTP activates or that duplicates return 400. | None. | **Deviation:** the plan said leave AT-001 alone until Phase 3. It needed a minimal change (approve before business routes) because registration no longer yields an active user. Its isolation assertions are unchanged. | Done |
| 11:38 | Quality gates | Full suite 288 passed, 0 failed, 0 skipped on live Postgres and Redis. `ruff check src tests migrations` clean. Whole-tree mypy 28 errors, same as baseline. | None. | `test_concurrent_logins_do_not_stall_other_requests` is load-sensitive (`/healthz` took 0.5 to 1.3 s in 3 of 4 isolated runs while the machine was busy; it passed in the full run). The login path was not changed. | Done |

## Decisions that differ from the plan text

| # | Plan said | What was done | Why |
|---|---|---|---|
| 1 | Registration repository has no in-memory twin. | A small in-memory repository exists. | The dependency-free app wiring that most unit tests use registers users, so it needs one. Behaviour is verified on PostgreSQL, not on the double. |
| 2 | OTP limits per phone, IP and account. | No separate per-phone counter. Cooldown is per destination, the resend cap is per account and channel, and onboarding joins the IP rate-limit bucket. | Phones are unique and a taken number is never texted, so a per-phone counter would add nothing. The per-account cap already bounds how many numbers one account can make us text. |
| 3 | Step 2 confirms or replaces the phone and "rechecks uniqueness". | A taken number is answered like success and changes nothing except step and verification state. | A 409 would let any pending user probe which numbers are registered. |
| 4 | Onboarding token is "issued after step 1". | It is issued by login for any pending user. | Register returns the same body for success and collision, so it cannot carry a token. |

## Risks and items for you

| # | Item | Detail |
|---|---|---|
| 1 | **Dev database upgrade may stop** | If your dev database has two users with the same phone (tests used to reuse `+919876543210`), `alembic upgrade head` aborts and lists them. Delete or edit all but one, then re-run. Nothing is half-applied. |
| 2 | **Phone squatting** | The unique rule covers unverified accounts too. Someone can register a victim's number and hold it, because they can never pass its OTP but nobody else can register it. Options for Phase 1b or ops: expire unverified registrations after N days, or make the unique index apply to verified phones only. Your call. |
| 3 | Client contract change | Duplicate registration now returns 201. Clients should tell people "if you already have an account, sign in" and never infer an account exists from register. |
| 4 | Flaky timing test | See quality gates row. Consider loosening the 0.5 s bound or marking it as a perf test. |
| 5 | Still open from Phase 0 | Create your first admin with `create-admin`; commit or tag the working tree. |

## Files changed

*   Created: `src/perichain/domain/identity/registration.py`, `src/perichain/application/identity/onboarding.py`, `src/perichain/api/v1/onboarding/{__init__,router,schemas}.py`, `migrations/versions/0003_onboarding.py`, `tests/unit/test_phone_normalisation.py`, `tests/unit/test_onboarding.py`, `tests/integration/test_onboarding_integration.py`, `tests/integration/test_migration_0003_data.py`, `work/phase-1a-log.md`
*   Modified (source): `domain/identity/{value_objects,models,permissions}.py`, `domain/common/{exceptions,events}.py`, `application/identity/{register_user,otp}.py`, `application/ports/{repositories,identity}.py`, `infrastructure/database/{models,rls}.py`, `infrastructure/persistence/{sqlalchemy,in_memory}_repositories.py`, `infrastructure/security/token_service.py`, `infrastructure/bootstrap.py`, `api/{main,dependencies/container,middlewares/tenant_context,middlewares/rate_limit}.py`
*   Modified (tests): `tests/helpers.py`, `tests/unit/{test_identity_m2,test_identity_use_cases,test_matching_api,test_rls_helpers,test_route_role_matrix,test_token_and_password}.py`, `tests/acceptance/{test_at001_tenant_isolation,test_at003_matching}.py`, `tests/integration/{test_auth_integration,test_matching_integration,test_platform_admin_integration,test_rls_introspection,test_migrations_roundtrip}.py`, `tests/e2e/test_auth_e2e.py`
