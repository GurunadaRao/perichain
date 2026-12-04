# Postman API test files

## Import

1. Open Postman → **Import**.
2. Select both files:
   - `PeriChain-Auth.postman_collection.json` (collection name: **PeriChain API**)
   - `PeriChain-Local.postman_environment.json`
3. Select the **PeriChain Local** environment in the environment picker.

The collection targets `http://localhost:8000` by default. Override the `baseUrl`
collection or environment variable if the server runs elsewhere.

## Run order

Run folders in this order:

1. `00 - Health & Observability` — liveness, readiness, Prometheus metrics.
2. `01 - Registration & Tokens` — creates a unique user, logs in, rotates the refresh token.
3. `02 - OTP Verification` — verifies PHONE then EMAIL; captures `dev_code` values in development.
4. `03 - Profile, Users & RBAC` — profile/user queries plus expected 401/403 negative checks.
5. `04 - Decision Engine & Matching` — ranked match results, transparent score factors,
   plus expected 401/422 negative checks.
6. `05 - Session Cleanup` — logout and post-logout token revocation check.

The matching folder returns an empty `items` list unless `match_candidates` has
`ACTIVE` rows with `verification_status` `VERIFIED` or `KYC_VERIFIED`. These are
public read-model projections seeded by an operator; seed at least one to exercise
the scoring assertions meaningfully. Rows from other tenants are intentionally
visible **only** when verified, and never expose `tenant_id` in the response.

Tokens (`accessToken`, `refreshToken`), ids (`userId`, `tenantId`) and OTP codes are
written to **collection variables** automatically by test scripts. A fresh
`testEmail` is generated on every collection run, so re-import/re-run is safe.

## Regenerating

```powershell
python scripts/generate_postman_collection.py
```
