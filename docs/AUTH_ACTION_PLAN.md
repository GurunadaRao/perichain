# PeriChain Authentication & Authorization: Status Review and Action Plan

- **Scope:** identity module end to end (API → middleware → use cases → domain → adapters → DB/Redis), plus API versioning, edge gateway, and MSG91 OTP.
- **Basis:** code reading of `src/perichain/**`, `docker/`, `migrations/`, `tests/`. Unit tests were run (3 non-auth failures, see §1). **Integration/e2e tests were not run**; findings marked *(by reading)* need an integration test to confirm.
- **Target:** OWASP ASVS L2 + independent pentest. "No attack possible" is not a provable property; the plan makes bypasses *detectable, bounded and tested*.

---

## 1. Current implementation status

### 1.1 Implemented and sound
| Area | What exists | Where |
|---|---|---|
| Passwords | Argon2id (t=3, m=64 MiB, p=2), digest value-object masked in repr | `infrastructure/security/password_hasher.py` |
| Access token | JWT 15 min (config-capped ≤15), `iss/aud/exp/iat/sub/jti/tenant_id` required, algorithm pinned on decode, `jti` denylist on logout | `token_service.py` |
| Refresh token | Opaque 48-byte random, only SHA-256 stored, atomic `GETDEL` rotation, replay → revoke whole family | `token_service.py` |
| OTP | CSPRNG 6 digits, HMAC digest only stored, 5-min TTL, 5 attempts, 60 s cooldown, 5 resends/h, atomic single-claim | `application/identity/otp.py`, `otp_service.py` |
| RBAC | Deny-by-default `require_permissions`, role→permission map, unknown role = none | `api/dependencies/auth.py`, `domain/identity/permissions.py` |
| Tenant isolation | Context bound from verified token only; Postgres RLS `ENABLE`+`FORCE`; non-superuser runtime role; cross-tenant ID → 404 | `tenant_context.py`, `rls.py`, `02-runtime-role.sh`, AT-001 |
| Registration | Role allowlist (privileged roles refused), uniform rejection error | `domain/identity/models.py` |
| Audit | Per-tenant SHA-256 hash chain, row-locked head, append-only RLS | `audit_sinks.py`, `domain/common/events.py` |
| Edge basics | Sliding-window Lua limiter + quota headers, sanitized correlation IDs, standard error envelope, structured logs without secrets, `/healthz` `/readyz` `/metrics`, prod config validator | `middlewares/*`, `config.py` |

### 1.2 Endpoints today (`/api/v1`)
`POST /auth/register`, `/login`, `/refresh`, `/logout`, `/otp/send`, `/otp/verify` · `GET /auth/me`, `/auth/users`, `/auth/users/{id}`, `/auth/admin/tenants`.

### 1.3 Not present at all
Password reset/change · email verification · MFA at login (OTP today only *verifies a contact*, login is password-only) · session list / logout-all · tenant-admin role, user invite/management · platform-admin provisioning workflow (the code comment promises one) · MSG91 · email OTP delivery · API gateway · API deprecation policy · JWKS / key rotation · security headers · security-event metrics/alerts.

### 1.4 Baseline test state
`pytest -m "not integration and not e2e"`: **3 failures, none in auth**: `test_readyz_endpoint` (needs live deps), two telemetry-event tests (field drift). There are **no tests at all** for lockout, timing, JWT attack cases, or security headers.

---

## 2. Findings (ranked)

Severity: **C** critical · **H** high · **M** medium · **L** low.

### Authentication
| ID | Sev | Finding | Evidence |
|---|---|---|---|
| F-01 | **H** | **Failed-login lockout and its audit row are rolled back.** `AuthenticateUserUseCase` saves the counter then raises; the request-scoped DB provider does `except Exception: rollback` (FastAPI 0.110 re-raises endpoint exceptions into yield-dependencies). With real Postgres the counter never persists, so the 5-attempt lock likely never triggers. In-memory tests hide it. *(by reading)* | `authenticate.py:60-69`, `engine.py:59-69` |
| F-02 | **H** | **Insecure defaults.** `APP_ENV="development"`, `APP_DEBUG=True` by default. A prod deploy missing one env var runs the Mock OTP adapter and returns `dev_code` in the API response (OTP bypass). `staging` is treated as non-prod. | `config.py:27-28`, `router.py:115-119`, `bootstrap.py:114-125` |
| F-04 | **H** | **Timing + status enumeration.** Unknown email returns before any Argon2 work; registering an existing email returns before hashing and as 400 vs 201. | `authenticate.py:56-58`, `register_user.py:39-42` |
| F-05 | **H** | **Argon2 blocks the event loop** (sync call in async handler) ~50-100 ms each → cheap DoS amplifier. | `password_hasher.py:22-29` |
| F-06 | **H** | **Unauthenticated failures write DB audit rows to one shared SYSTEM-tenant chain** that is row-locked per append: attacker-controlled write rate, lock contention, unbounded table growth. | `authenticate.py:57`, `audit_sinks.py:52-59` |
| F-07 | M | **Lockout DoS.** Failures while locked re-arm the lock; policy is per-account only, so anyone can keep a victim locked out. | `models.py:211-216` |
| F-20 | M | Password policy is length-only (12-128); no breached-password check; no `check_needs_rehash` on login. | `schemas.py:21`, `password_hasher.py` |

### Tokens and sessions
| ID | Sev | Finding | Evidence |
|---|---|---|---|
| F-08 | **H** | **No session identity.** Logout without a refresh token leaves it valid; no logout-all; account suspension does not revoke anything (`revoke_all_for_user` only runs on replay); refresh lifetime slides forever; refresh state lives only in Redis (flush = everyone logged out); family list is a non-atomic read-modify-write. | `authenticate.py:157-160`, `token_service.py:145-159` |
| F-09 | **H** | **Stale authority.** Role, permissions and PLATFORM (RLS-bypassing) scope come from the 15-min token snapshot; demoted admin keeps platform scope. **Tenant status is never checked** at login/refresh. | `tenant_context.py:64-66`, `authenticate.py` (no tenant load) |
| F-10 | **H** | **JWT hygiene.** HS256 shared secret; `JWT_ALGORITHM` free-text with no allowlist; dev secret is per-process random so tokens fail across workers/restarts (not stateless); same secret also keys OTP HMAC; no `kid`, rotation or leeway. | `config.py:34`, `bootstrap.py:110,118,125` |
| F-19 | M | Cached JSON is parsed with raw `payload["x"]` / `uuid.UUID(...)`: corrupt or missing field → `KeyError/ValueError` → 500 (violates the "no unchecked null" goal). | `token_service.py:170,176,194` |

### OTP / MSG91
| ID | Sev | Finding | Evidence |
|---|---|---|---|
| F-11 | **H** | Provider is Twilio only. `EMAIL` channel is a **silent no-op yet reports success**. Delivery failure → 500 *after* cooldown and challenge were stored; plaintext code stays in the adapter's `_codes` dict. | `otp_service.py:44,69-70,101-102` |
| F-12 | **H** | **SMS-pumping / cost abuse.** Registration is free and unauthenticated; phone is unverified at signup; limits are per-user only (no per-destination, per-IP, daily budget, CAPTCHA, country rules). | `otp.py:60-73` |
| F-25 | M | OTP digest is `HMAC(code)` with no binding to challenge/user: a Redis read lets an attacker invert 10^6 codes instantly. Ownership is checked *after* consuming the challenge. | `otp_service.py:30`, `otp.py:140-144` |
| F-21 | M | Phone validation is a regex, not E.164/region aware. MSG91 needs country-coded numbers. | `value_objects.py:9` |

### Authorization
| ID | Sev | Finding | Evidence |
|---|---|---|---|
| F-17 | **H** | Missing capability: tenant-admin role, invites/user management, platform-admin provisioning, `USERS_MANAGE`/`TENANTS_MANAGE`/`AUDIT_READ` have no endpoints; `can_transact()` (verified-only participation, FR-IDN-002) is **not enforced** by any dependency. Every self-registered tenant has exactly one user. | `permissions.py`, `models.py:142` |
| F-18 | M | `AUDITOR` holds `TENANTS_READ` and can call the "admin" tenant list; only RLS narrows the result. App-layer permission is broader than intent. | `permissions.py:37-45` |
| F-15 | M | `system` RLS scope can read/write **every** user row and is used by login, refresh *and* register. One SQL bug there is cross-tenant. | `rls.py` users policies |

### Platform / edge / data
| ID | Sev | Finding | Evidence |
|---|---|---|---|
| F-03 | **H** | **Rate limiter fails open** on any Redis error; keyed on socket peer only (behind a proxy all users share one key); no per-account/credential-stuffing key. | `rate_limit.py:47,52-55` |
| F-16 | **H** | No security headers, no `Cache-Control: no-store` on token responses, no CORS/TrustedHost, no body-size or timeout limits; `/docs`, `/openapi.json`, `/metrics` public in every environment. | `main.py:58,194` |
| F-13 | **H** | Runtime DB role has `CREATE` on schema and owns tables → a compromised app can `DISABLE ROW LEVEL SECURITY` / drop audit policies; audit immutability rests on policy alone. | `02-runtime-role.sh:18` |
| F-14 | M | Migration `0001` calls `Base.metadata.create_all` from live models: not reproducible, no schema history. | `0001_auth_schema.py`, `schema.py:27` |
| F-22 | M | Test gaps listed in §1.4; AT matrix has only AT-001/AT-003. | `tests/` |
| F-23 | L | User/tenant resources live under `/auth/*`; no deprecation/sunset policy; no `Idempotency-Key`. | `router.py` |
| F-24 | L | DB engine is built at import from global settings (`echo=APP_DEBUG`), ignoring injected settings. | `engine.py:18-24` |

---

## 3. Target design

### 3.1 Token and session model (stateless access, durable sessions)
- **Access token:** JWT, 10 min, **EdDSA (Ed25519) or RS256** with `kid`; public keys at `/.well-known/jwks.json`; claims `sub, tid, sid, role, ver, jti, iss, aud, iat, nbf, exp`; allowlist the algorithm in `Settings` (reject anything else at startup); 30 s leeway.
- **Session table (Postgres, durable):** `sessions(id, tenant_id, user_id, family_id, device, ip, ua, created_at, last_used_at, absolute_expires_at, revoked_at, revoked_reason)`; refresh tokens hashed in `refresh_tokens(session_id, digest, rotated_to, used_at)`. Redis is a cache and the revocation denylist only.
- **Revocation by `sid`** (one Redis key per revoked session, TTL = access lifetime) replaces per-`jti` entries; logout, logout-all, suspension, role change, password change all revoke sessions. `ver` (user token-version) bump invalidates all tokens instantly.
- **Absolute session cap** (e.g. 30 days) plus idle timeout; rotation never extends past the cap. Replay of a rotated token revokes that **family** (one device), not every device, and raises a security event.
- **Fail-closed:** if the revocation store is unreachable, authenticated requests get `503`, never silently pass. Cached payloads parsed through typed models, no raw dict indexing.
- **Web clients:** refresh token in `HttpOnly; Secure; SameSite=Strict` cookie scoped to `/api/v1/auth` with CSRF double-submit; **mobile clients** receive it in the body. Same endpoints, selected by `X-Client-Type`.

### 3.2 Login flow
1. Edge rate limit (IP) + app limit keyed on `hash(email)` and `(ip,hash(email))`.
2. Always do one Argon2 verify (against a dummy hash if the user is unknown), in a bounded threadpool.
3. Check user status **and tenant status**; generic error for every failure; failures never extend an active lock; progressive delay instead of hard lock beyond N.
4. Step-up MFA by policy: mandatory for `PLATFORM_ADMIN`/`AUDITOR`/tenant admins (TOTP + recovery codes), OTP step-up on new device/IP for others. Response `mfa_required` + short-lived challenge.
5. Create session, issue tokens, `no-store` headers, emit security event (not a DB audit row for unknown subjects).
6. On success: rehash if params changed.
- Registration returns the **same 202 response** whether or not the email exists; ownership proven by emailed link.
- Password policy: length ≥12, breached-password check (k-anonymity range API or offline list), no composition rules; change/reset flows revoke all sessions.

### 3.3 OTP via MSG91
Keep verification local (our digest, attempts, TTL, Redis challenge) and use MSG91 **for delivery only**. This preserves the current tested state machine and avoids double state.
- **Ports (ISP):** split `IOTPVerificationService` into `IOTPCodec` (generate + digest + verify) and `IOTPSender.send(destination, channel, code, ttl)`. Implementations: `Msg91SmsSender`, `Msg91EmailSender` (or an SMTP sender), `ConsoleSender` (dev only). The plaintext code is a local variable passed once to the sender; delete the `_codes` registry.
- **Digest:** `HMAC(otp_key, challenge_id | user_id | purpose | code)` with a dedicated key (not the JWT key).
- **MSG91 call** (confirm against current MSG91 docs before coding; written from memory): `POST https://control.msg91.com/api/v5/otp` with `authkey` header, `template_id`, `mobile` as country-coded digits (`91XXXXXXXXXX`), our own `otp` value and expiry. **India needs TRAI DLT registration**: entity, sender ID and approved OTP template. This is a business lead-time item, start it now.
- **Settings:** `MSG91_AUTH_KEY` (SecretStr), `MSG91_TEMPLATE_ID`, `MSG91_SENDER_ID`, `OTP_PROVIDER=msg91|console`; prod validator requires them and **forbids `console`**. Replace the Twilio vars.
- **Reliability:** connect 2 s / read 5 s timeout, circuit breaker, no blind retry (avoid double SMS); on delivery failure delete the challenge **and** release the cooldown, return `503 OTP_DELIVERY_UNAVAILABLE`; delivery-report webhook optional (signature-verified).
- **Anti-pumping (F-12):** per-destination (hashed phone) 3/h and 10/day across all accounts; per-IP and per-tenant limits; global daily SMS budget with alert and kill-switch; allowlist countries (start `IN`); CAPTCHA/attestation on register and first OTP; phone parsed with `phonenumbers` (E.164, mobile type only).
- **Channels:** remove the silent no-op; unsupported channel → `400`.

### 3.4 Authorization model
- Add `TENANT_ADMIN`; registrant becomes it. Invite flow: admin invites by email (single-use signed token), invited user sets password, joins **that** tenant. `USERS_MANAGE` endpoints: list, change role (within tenant), suspend, remove: each revokes sessions and bumps `ver`.
- Platform admin created only by a CLI/migration-time command with a break-glass audit event; never via API; mandatory TOTP.
- Separate permission from **verification state**: `require_verified()` dependency enforcing `can_transact()` on contract/shipment writes.
- Narrow permissions: remove `TENANTS_READ` from `AUDITOR`; platform scope only when the DB confirms the user is still a platform admin (cached ≤60 s, keyed by `ver`).
- Policy tests generated from the permission matrix: every route × role → expected status, fails CI if a route lacks an explicit policy.

### 3.5 Database and RLS
- Three roles: **owner/migrator** (DDL, never used at runtime), **app** (DML only, `NOBYPASSRLS`, no `CREATE`, `REVOKE UPDATE, DELETE, TRUNCATE ON audit_events`), **readonly** (analytics).
- Replace broad `system` scope: login uses a `SECURITY DEFINER` function `auth_lookup(email_hash)` returning only the columns needed; registration gets an insert-only scope; refresh uses the session table under the user's own tenant.
- Rewrite migrations as explicit DDL (Alembic revision per change, `alembic check` in CI). Add `email_hash` (HMAC) lookup column; keep `citext`/lowercased unique.
- Unknown-subject login failures go to the structured security log and a Redis counter, **not** the audit chain.

### 3.6 API design (v1) and versioning
- **Path major version** `/api/v1`; every response carries `API-Version: 1`. Breaking change = `/api/v2` served in parallel; old version gets `Deprecation: true` + `Sunset: <date>` + `Link: rel="successor-version"` for ≥6 months. OpenAPI published per version; CI diffs it (`oasdiff`) and fails on breaking changes to a released version.
- **Resource layout:**

| Resource | Endpoints |
|---|---|
| Credentials/session | `POST /auth/register` · `/auth/login` · `/auth/login/mfa` · `/auth/refresh` · `/auth/logout` · `/auth/logout-all` · `/auth/password/forgot` · `/auth/password/reset` · `/auth/password/change` |
| Verification | `POST /auth/verification/{phone,email}/send` · `/verify` |
| Self | `GET /me` · `GET /me/sessions` · `DELETE /me/sessions/{id}` · `POST /me/mfa/totp` |
| Tenant users | `GET/POST /users` · `GET/PATCH/DELETE /users/{id}` · `POST /invitations` |
| Platform | `GET /platform/tenants` · `PATCH /platform/tenants/{id}` (separate router, IP-restricted at the gateway) |
| Discovery | `GET /.well-known/jwks.json` · `/healthz` · `/readyz` |

- Contracts: keep the existing error envelope and stable `code` catalogue (documented, never renamed); `Idempotency-Key` on `register` and `invitations`; `Cache-Control: no-store` + `Pragma: no-cache` on all auth responses; `429` always with `Retry-After`; strict request models (`extra="forbid"` already); max body 64 KiB on auth routes; `Content-Type: application/json` enforced.
- Contract tests: Schemathesis against the OpenAPI document in CI.

### 3.7 API gateway view

```
                    Internet clients (web / Flutter / partners)
                                   │ HTTPS (TLS 1.2+, HSTS)
                                   ▼
        ┌────────────────────── EDGE / API GATEWAY ──────────────────────┐
        │ WAF + bot rules  │ TLS termination │ global + per-key rate limit │
        │ request size/time limits │ CORS allowlist │ strip hop/untrusted   │
        │ headers, inject X-Request-ID │ JWT pre-check via JWKS (sig, exp,  │
        │ aud, iss) │ route policy:  /auth/*  public + strict limits        │
        │                            /platform/* IP allowlist + mTLS        │
        │                            /metrics    internal network only      │
        └───────────────────────────────┬────────────────────────────────┘
                                        │ mTLS, trusted-proxy headers only
                                        ▼
        ┌──────────────────── PeriChain API (stateless, N replicas) ───────┐
        │ ASGI middleware: correlation → security headers → limits →       │
        │ authn (JWT verify + sid denylist) → tenant ctx → RBAC dependency │
        │ routers: auth │ me │ users │ platform │ (contracts, shipments…)   │
        └───────┬──────────────────┬───────────────────┬──────────────────┘
                ▼                  ▼                   ▼
        PostgreSQL (RLS,      Redis (limits,      MSG91 (SMS/email OTP,
        sessions, audit)      denylist, cache)    via circuit breaker)
```
- **The gateway never replaces app-side checks.** It does coarse, cheap rejection (signature, expiry, limits, size, IP policy); the service still verifies tokens, checks `sid`, enforces RBAC and RLS.
- Choose one product (Kong, Envoy/Istio, Traefik, NGINX, or the cloud provider's gateway); the plan assumes **Kong or Envoy** for JWKS validation and Redis-backed limits. Local dev: add it to `docker-compose.yml`.
- Service must trust `X-Forwarded-For` **only** from the gateway CIDR (uvicorn `--forwarded-allow-ips`), fixing the per-IP limiter key (F-03).

### 3.8 Observability and detection
- Metrics: `auth_login_total{result}`, `auth_lockout_total`, `auth_refresh_replay_total`, `otp_sent_total{provider,result}`, `otp_cost_budget_remaining`, `rate_limit_rejections_total{bucket}`, `session_revoked_total{reason}`.
- Alerts: refresh-replay > 0, login failure ratio spike, OTP volume > baseline ×3, SMS budget 80 %, limiter/Redis down, JWKS key age.
- Security event log (JSON) with `ip`, `ua_hash`, `session_id`, `correlation_id`; never emails/phones in clear (hash or mask).
- Audit chain: add periodic verifier job that re-walks the chain and alerts on mismatch; export to WORM storage.

---

## 4. Phased action plan

### Phase 0: defects first (target ≈ 3-4 days)
Each item lands with a failing test first.
| # | Task | Closes |
|---|---|---|
| 0.1 | Persist failed-login state and audit **outside** the request transaction that rolls back (separate short transaction / `commit` before raising). Integration test: 5 bad passwords → locked | F-01 |
| 0.2 | Default `APP_ENV` to `production` semantics: explicit env required; env enum `local/test/staging/production`; Mock OTP and `dev_code` only for `local/test`; startup refuses otherwise | F-02 |
| 0.3 | Dummy-hash verify for unknown user; uniform register response; Argon2 in bounded threadpool; `check_needs_rehash` | F-04, F-05, F-20 |
| 0.4 | Remove DB audit write for unknown-subject failures → security log + counter | F-06 |
| 0.5 | Do not extend an active lock; add per-`hash(email)` limiter | F-07 |
| 0.6 | Limiter fail-closed on `/auth/*` (local in-process fallback bucket); trusted-proxy IP resolution | F-03 |
| 0.7 | Security-headers + `no-store` middleware, TrustedHost, body-size cap; disable `/docs`,`/openapi.json` in prod; move `/metrics` off the public router | F-16 |
| 0.8 | Settings: algorithm allowlist, leeway, separate OTP key, fail startup without `SECRET_KEY` outside `local` | F-10 (part) |
| 0.9 | Check tenant status at login and refresh; `logout` revokes the session even without body token | F-09, F-08 (part) |
| 0.10 | Typed parsing of cached payloads (pydantic), no raw indexing | F-19 |
| 0.11 | Fix the 3 unrelated failing unit tests so the gate is green | baseline |

**Exit:** all P0 tests green on real Postgres+Redis (CI service containers); lockout test passes.

### Phase 1: MSG91 OTP (≈ 1 week; DLT approval runs in parallel, start day 1)
1.1 Split OTP ports (`IOTPCodec` / `IOTPSender`) · 1.2 `Msg91SmsSender` with timeouts, breaker, error mapping · 1.3 digest binding + dedicated key · 1.4 ownership check before consume · 1.5 anti-pumping limits + budget + country allowlist + `phonenumbers` · 1.6 failure path releases cooldown/challenge, `503` code · 1.7 email sender or remove channel · 1.8 settings/validator swap Twilio→MSG91 · 1.9 contract tests with a recorded MSG91 stub; manual staging test with a DLT-approved template.
**Exit:** AT-A04, AT-A05, AT-A06 (§5) pass.

### Phase 2: sessions and tokens (≈ 1.5 weeks)
2.1 `sessions` + `refresh_tokens` tables and migration · 2.2 `sid`/`ver` claims, denylist by `sid`, fail-closed 503 · 2.3 asymmetric signing + `kid` + JWKS endpoint + rotation runbook · 2.4 absolute/idle expiry, family-scoped replay response · 2.5 `/me/sessions`, `/auth/logout-all` · 2.6 suspension/role-change/password-change revoke sessions · 2.7 web cookie mode + CSRF.
**Exit:** AT-A02, AT-A03, AT-A07; kill Redis mid-test, requests fail closed.

### Phase 3: authorization completeness (≈ 1.5 weeks)
3.1 `TENANT_ADMIN`, invitations, user management endpoints · 3.2 platform-admin provisioning command · 3.3 `require_verified()` · 3.4 permission tightening (F-18) and DB-confirmed platform scope · 3.5 route×role matrix test · 3.6 TOTP MFA + recovery codes (mandatory for privileged roles) · 3.7 password reset/change and email verification.
**Exit:** AT-A01, AT-A08, AT-A09; coverage test fails when a route has no policy.

### Phase 4: API surface, versioning, gateway (≈ 1 week)
4.1 Re-home routes per §3.6 (keep old paths as deprecated aliases with `Deprecation/Sunset` headers) · 4.2 `API-Version` header, OpenAPI export + `oasdiff` CI · 4.3 `Idempotency-Key` · 4.4 gateway in compose + policies per §3.7 · 4.5 Schemathesis in CI.
**Exit:** AT-A10; direct-to-service requests from outside the gateway network are refused.

### Phase 5: database hardening (≈ 3-4 days, can overlap Phase 2)
5.1 Owner/app/readonly roles, `REVOKE` on audit table · 5.2 explicit DDL migrations, `alembic check` in CI · 5.3 `SECURITY DEFINER` login lookup and narrower scopes · 5.4 audit-chain verifier job.
**Exit:** AT-A11 (runtime role cannot `ALTER`/`DISABLE RLS`/`UPDATE audit_events`).

### Phase 6: verification and operations (≈ 1 week, continuous)
6.1 Metrics and alerts (§3.8) · 6.2 STRIDE threat model + OWASP ASVS L2 checklist mapped to tests · 6.3 CI security gates: `ruff`, `mypy --strict`, `bandit`, `semgrep`, `pip-audit`, `gitleaks`, container scan · 6.4 ZAP baseline against the gateway URL · 6.5 load test auth endpoints (Argon2 capacity, limiter behavior) · 6.6 external pentest and fix window · 6.7 runbooks: key rotation, SMS-budget kill-switch, mass session revoke.

---

## 5. Acceptance tests to add (auth series)
| ID | Verifies |
|---|---|
| AT-A01 | Every route × every role returns the expected status; unauthenticated is 401, wrong role 403, cross-tenant 404 |
| AT-A02 | JWT attacks rejected: `alg=none`, HS/RS confusion, wrong `aud`/`iss`, expired, tampered, missing `sid`, refresh token used as bearer |
| AT-A03 | Refresh rotation; replay kills only that family; logout/logout-all/suspension/role-change revoke access within one request |
| AT-A04 | OTP: 5-attempt lock, expiry, single-use, ownership mismatch cannot burn another user's challenge |
| AT-A05 | OTP anti-pumping: per-destination, per-IP, budget kill-switch; provider outage → 503 and no stuck cooldown |
| AT-A06 | Production boot fails without MSG91 settings or with `console` provider; `dev_code` never returned outside `local/test` |
| AT-A07 | Redis down → auth fails closed (503) and limiter does not open |
| AT-A08 | Lockout persists on real Postgres; lock not extendable; no user-existence difference in status, body, or timing (statistical test) |
| AT-A09 | Tenant suspended → login, refresh and existing tokens denied |
| AT-A10 | Security headers, `no-store`, CORS allowlist, body-size limit, `/docs` & `/metrics` closed in prod config |
| AT-A11 | Runtime DB role cannot disable RLS or modify audit rows; RLS blocks cross-tenant read/update |

---

## 6. Decisions needed from you
1. **MFA scope:** mandatory TOTP for admin/auditor + OTP step-up on new device (recommended), or OTP for everyone at every login?
2. **Signing:** EdDSA/RS256 + JWKS (recommended; enables the gateway to validate without the secret) or stay on HS256 with rotation?
3. **Clients:** web (cookie refresh) and mobile (body refresh) both, or one?
4. **Gateway product:** Kong, Envoy, Traefik, NGINX, or a cloud gateway?
5. **Email OTP/verification provider:** MSG91 email, or SMTP/SES?
6. **MSG91 DLT status:** is the entity/sender ID/OTP template already registered? This gates production SMS.
7. **Countries:** India (+91) only at launch?

## 7. Risks
- DLT approval can take days to weeks and blocks real SMS; use the console sender only in `local/test`.
- Phases 2 and 5 change schema and token format; ship behind a dual-accept window (old + new tokens) for one access-token lifetime.
- Moving Argon2 to a threadpool needs a concurrency cap; size it from the Phase 6 load test.
