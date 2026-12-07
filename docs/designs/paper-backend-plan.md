# PeriChain Backend: Build Plan for the Research-Paper Scope

*   **Author:** GurunadaRao
*   **Status:** Draft v3 (two EGM review rounds applied; awaiting a third)
*   **Date:** 2026-12-06

--------------------------------------------------------------------------------

## Overview

This plan turns the backend into the system described in Hussain et al.,
"Enhancing Supply Chain Efficiency in India" (*Sustainability* 2025, 17, 808;
PDF at `docs/RESEARCH.pdf`). The paper describes authentication, a
contract-specific social network, geolocation and a future ML market analyzer.
Flutter comes later. This plan covers the backend only (FastAPI, PostgreSQL,
Redis, S3-compatible store).

**Committed scope is Phases 0 to 3** (four new migrations, 0003 to 0006):

0. Foundations: missing tests, frozen migrations, platform-admin proof
1. Registration (1a state and phone uniqueness, 1b evidence and admin approval)
2. Geo-enabled business registry, listings and counterparty search
3. Contracts across two tenants, with a per-contract audit chain and stock
   reservation

Deferred to separate designs: contract feed, lane work, market analyzer,
shipment states, amendments, breach handling. Telemetry and shipments stay
parked.

Terminology: a **tenant** is one business; each tenant has exactly one
`BusinessProfile` and one owner user (1:1:1). A contract's two **parties** are
tenants; "participant" means a user acting for a party; the other party is the
**counterparty**. EGM is the review process used for this document.

The plan is written against the working tree on 2026-12-06 (the only commit is
`93dcec1`; many files are modified or deleted and uncommitted). Before Phase 0,
commit or tag the tree as the baseline for mypy, coverage and migration
downgrade checks.

## Decisions Recorded

*   **D1. Contract parties are tenants** (`buyer_tenant_id`, `seller_tenant_id`).
    Reason: a counterparty is by definition another business, and
    `users_select` (`infrastructure/database/rls.py`) hides other tenants' users,
    so a creator cannot even name a counterparty user. User ids are kept only as
    `created_by_user_id` and event actor. (Multi-staff tenants are out of scope,
    D6; a membership table is the later path.)
*   **D2. Each contract has its own append-only event chain**
    (`contract_events`), written by whichever party acts, readable by both
    parties. Tenant-level events (signup, approval) stay in the existing
    per-tenant `audit_events` chain. This replaces the earlier idea of writing
    contract events into each actor's tenant chain.
*   **D3. Roles:** `UserRole` has eight values (PLATFORM_ADMIN, FARMER,
    MANUFACTURER, DISTRIBUTOR, RETAILER, LOGISTICS_PROVIDER, AUDITOR,
    SYSTEM_SERVICE). Five are self-registrable and kept as is. `PLATFORM_ADMIN`
    is never self-registered; it is created by a CLI command.
*   **D4. Either party may create a draft**; `initiated_by` records which.
*   **D5. No social sign-in.**
*   **D6. Multi-staff tenants and invites are out of scope.**
*   **D7. Geocoder v1 is a static PIN-centroid table**, as the paper used.
*   **D8. No `SECURITY DEFINER` functions.** The runtime role `perichain_app`
    also owns the tables, and every table is `FORCE ROW LEVEL SECURITY`
    (`docker-compose.yml:71`, `docker/init-scripts/02-runtime-role.sh`), so a
    definer function owned by that role gains nothing. Every write runs in the
    owning tenant's own session under plain RLS. Stock is therefore reserved in
    the **seller's** session (Phase 3). Platform scope (admin) may write the
    few tables named below.

## The Problem

The paper says about 40% of Indian food production is wasted because farmers,
manufacturers, distributors and retailers cannot find or trust each other and
have no shared record of what was agreed. The platform fixes this with verified
identities, contracts, nearby-partner search and (future) a progress feed and
demand prediction.

What the backend has today (checked in code):

| Paper feature | In the code now | Missing |
|---|---|---|
| Email + phone OTP, password login, lockout, token rotation | Built; tests exist (not re-run for this plan) | None for this scope |
| 3-step signup with designation check | One-step register creating a tenant and a user (`application/identity/register_user.py`); user statuses `PENDING_VERIFICATION`, verification `PHONE_VERIFIED` | Address, PIN, step state, evidence, admin approval |
| One account per phone | Email unique (`uq_users_email_global`); `users.phone_number` NOT NULL, not unique; `PhoneNumber` only strips separators and checks 7 to 15 digits | Unique phone, E.164 normaliser with default region IN |
| Geo search | Haversine and `score_match` (`domain/catalog/matching.py`); bounding-box search over `match_candidates`; nothing writes it | Profiles, listings, `available_kg`, a writer |
| Platform scope | Already set when the JWT role is `PLATFORM_ADMIN` (`api/middlewares/tenant_context.py:67-68`) | Test that no normal token can produce it; a way to create the first admin (no CLI exists) |
| Contracts | `Contract` aggregate with user-id parties and `locked_batch_id`; `ContractStateMachine` (13 states, `ACTIVE` is legacy; normal path DRAFT → OFFERED → ACCEPTED); `IContractRepository`, `IContractReader`, `IInventoryLockPort` (`lock_batch` only) as Protocols; `OfferContractUseCase`, `AcceptContractUseCase`, a generic `TransitionContractUseCase`, `propose_amendment` and `approve_amendment` | **No implementation of any port, no tables, no routes, no migration** |

Only migrations `0001_auth_schema` and `0002_matching_read_model` exist. Both
call `create_*_schema_sync`, which runs `Base.metadata.create_all` from live
models, and RLS is applied from Python tuples in `rls.py`.

## Goals

*   G1: A new user completes the paper's 3-step signup, an admin approves, and
    the business is `VERIFIED`. One phone maps to one account.
*   G2: A verified business appears in search with real coordinates and a
    ranked S_geo, S_nat, S_int, S_total breakdown.
*   G3: Two businesses in different tenants create, offer, accept and cancel one
    contract; both read it and its event chain; no third tenant can.
*   G4: Every phase leaves the repo green: ruff, unit, integration against the
    migrated schema, RLS introspection test, layering test.

## Non-Goals

*   Flutter or any UI; feed, lanes, market analyzer (deferred designs).
*   Telemetry, excursions, shipments, proof of delivery, shelf-life scoring, and
    therefore also IN_TRANSIT, DELIVERED, FULFILLED, BREACHED endpoints and
    amendment endpoints. The domain code stays; no API exposes it.
*   Payments, invoicing, blockchain.
*   Social sign-in, MFA, password reset, durable sessions.
*   Multi-staff tenants.
*   Document uploads, virus scanning and evidence retention jobs (Phase 1b
    stores typed fields only).
*   Matching the paper's performance numbers (its tables are role statistics from
    4 to 14 users and are inconsistent).

## Open Questions

*   **Q-lanes, Q-market, Q-feed taxonomy.** Block only the deferred designs.
    Phase 2 uses a fixed category constant (below), owned by the author.

## Critical User Journeys (CUJs)

### CUJ 1: Signup and verification
*   **Given**: A person with an email, phone and a business.
*   **When**: They finish step 1 (name, email, password, email OTP), step 2
    (address, PIN, state, country, phone confirmation, phone OTP) and step 3
    (designation and typed evidence); an admin approves.
*   **Then**: The business is `VERIFIED` and searchable. A taken phone or email
    gets the same status and body as a new signup, and no code is delivered to
    anyone but the owner of that number or address.

### CUJ 2: Find a partner
*   **Given**: A verified retailer; verified farmers with listings.
*   **When**: The retailer searches "tomato, 500 kg, within 200 km".
*   **Then**: Ranked farmers return with distance and the four scores.

### CUJ 3: Contract across two tenants
*   **Given**: Two verified businesses in different tenants.
*   **When**: One creates a draft from a search result, offers it, the other
    accepts; the quantity is reserved from the seller's listing.
*   **Then**: Both read the contract and its event chain; a third tenant gets
    404 on every route.

## Technical Plan (Architecture)

### Standards for every phase

*   Layers: `domain` and `application` never import `infrastructure` or `api`
    (`tests/unit/test_architecture_boundaries.py`, exists).
*   Migrations 0001 to 0006 are explicit `op.create_table` and `op.execute` DDL
    with inline RLS SQL; none imports live `Base.metadata` (0001 and 0002 are
    rewritten in Phase 0).
*   Error envelope and `DomainException` codes are reused.
*   RLS returns zero rows, never an error, so "not found" and "not yours" are
    the same 404 from the use case, with identical body. Contract and profile ids
    are random UUIDs.
*   Object keys use `build_storage_key` (no leading slash). No uploads in this
    scope.
*   RLS policies and indexes ship live on migration. Routes ship when their
    phase exits (no feature flags).

### Session scopes

`app.scope` values: `tenant`, `platform`, `system` (existing). The onboarding
restriction is a **JWT claim** (`scope=onboarding`) enforced by middleware, not
an `app.scope` value; policies never see it. Whether a tenant may act is decided
by `BusinessProfile.status` in policies and use cases, not by a session flag.

### Data flow

```text
step1-3 ──> RegistrationApplication ──> admin approve ──> BusinessProfile VERIFIED
                                                             │ (platform session)
Listing change (tenant session) ──> match_candidates rows (same tx) ◄┘
search ──> bbox prefilter (public-verified RLS) ──> score (domain) ──> ranked
Contract(buyer_tenant, seller_tenant) ──> participant RLS
   seller acts (accept or offer) ──> reservation in seller's session
   every state change ──> contract_events (per-contract chain, both can read)
```

## Phase 0: Foundations (before any new table)

Files:

1.  `migrations/versions/0001_*.py`, `0002_*.py` (Modify). Replace the
    `create_*_schema_sync` calls with explicit DDL and inline RLS so later
    models cannot leak into them. 0001 and 0002 downgrades drop only their own
    objects (no `DROP TABLE ... CASCADE`) and restore prior policy text.
2.  `tests/integration/test_rls_introspection.py` (Create). Real Postgres, schema
    built by `alembic upgrade head`. Lists all tables in `public`; asserts
    `relrowsecurity` and `relforcerowsecurity`, except the allow-list
    (`alembic_version`). For every table with a cross-tenant policy it asserts
    the exact policy text expected (never `USING (true)`). Asserts the app role
    is not superuser and has no BYPASSRLS. (It may own tables; FORCE RLS applies
    to the owner by design.)
3.  `tests/integration/test_route_role_matrix.py` (Create). Enumerates
    `app.routes`; per non-public route, asserts the allowed roles and that an
    `onboarding`-claim token is rejected everywhere except the onboarding
    allow-list.
4.  `src/perichain/infrastructure/database/rls.py` (Modify). `apply_rls_policies`
    loops over both `RLS_STATEMENTS` and `MATCHING_RLS_STATEMENTS` (verified
    defect: it loops only the first). Add participant-policy helper.
5.  `tests/conftest.py` (Modify, lines about 110 to 132). Replace the
    drop-all and `create_auth_schema` bootstrap with `alembic upgrade head`
    (URL injected into `migrations/env.py`, which is async) and TRUNCATE between
    tests. Add a two-session fixture for concurrency tests.
6.  `src/perichain/cli.py` (Create). `create-admin`: creates a platform tenant
    and a `PLATFORM_ADMIN` user, connecting with `DATABASE_URL`. Test: no token
    for any other role yields `app.scope='platform'`.
7.  `tests/acceptance/test_at001_tenant_isolation.py`: mark the old assertions
    `xfail(strict)` now; rewrite to buyer, seller, outsider in Phase 3.

Verification: items 2 and 3 pass on today's tables; a scratch table without RLS
makes item 2 fail; `alembic downgrade base` then `upgrade head` round-trips on
an empty database; item 6 passes.

## Phase 1a: Registration state and phone uniqueness

**Status: DONE 2026-12-06.** See `work/phase-1a-log.md` for results and the four places
the implementation differs from the text below (in-memory twin, per-phone OTP counter,
taken-number response, when the onboarding token is issued).

Decisions:

*   **One status vocabulary per fact.** `User.status` stays `PENDING_VERIFICATION`
    until admin approval, then `ACTIVE`. `User.verification_status` is
    `PHONE_VERIFIED` after the phone OTP and `KYC_VERIFIED` at approval.
    `RegistrationApplication.step` only tracks onboarding:
    `STEP1_DONE → EMAIL_VERIFIED → CONTACT_DONE → PHONE_VERIFIED → SUBMITTED →
    APPROVED`; `REJECTED` returns the application to `PHONE_VERIFIED` with a
    reason, and the user may resubmit step 3 (maximum 3 submissions).
*   Step 1 **is** the existing register endpoint, extended to create the
    application row; there is no second register path. Step 1's phone is a
    draft; step 2 confirms or replaces it (replacing resets `is_phone_verified`
    and rechecks uniqueness). `/auth/otp/*` binds to the user, and the
    application reads the user's verification flags.
*   The onboarding token is a normal access token with claim `scope=onboarding`,
    issued after step 1, same lifetime as an access token. Middleware allows
    only `/onboarding/*`, `/auth/otp/*`, refresh and logout for it.
*   Phone: new E.164 normaliser with default region `IN`
    (`91…`, `0…` and `+91…` collapse to one value), in `domain/identity`.
    The 0003 migration needs the same logic in plain SQL (it cannot import app
    code).
*   Enumeration parity: a taken phone or email returns the same status and
    body as success and runs the same code path, including the password hash.
    Nothing is sent to a number or address that already belongs to another
    account. A real owner who registers again uses login or OTP resend. Test:
    status and body equality (not timing).

Files:

1.  `domain/identity/registration.py` (Create), `value_objects.py` (Modify:
    E.164 normaliser).
2.  `domain/common/exceptions.py`, `events.py` (Modify): `ONBOARDING_STEP_INVALID`
    (409); audit actions for step, submit, approve, reject.
3.  `application/ports/repositories.py` (Modify):
    `IRegistrationApplicationRepository`; `IUserReader.phone_exists` (system
    scope, like `email_exists`).
4.  `application/identity/onboarding.py` (Create); `register_user.py` (Modify:
    create the application, uniform collision response; today it raises
    `RegistrationRejectedException`).
5.  `application/identity/authenticate.py`, token claims and `token_service`,
    `api/dependencies/auth.py`, `api/middlewares/tenant_context.py`,
    `api/middlewares/rate_limit.py` (Modify): scope claim; OTP limits per phone,
    IP and account.
6.  `infrastructure/database/models.py` (Modify);
    `migrations/versions/0003_onboarding.py` (Create): `registration_applications`
    (tenant policy, plus platform SELECT and UPDATE); normalise phones; **abort
    on duplicates with a readable list**; then a unique index on
    `users.phone_number`. Downgrade drops the index and table.
7.  SQL repositories; contract-style tests run against Postgres (no in-memory
    twin).
8.  `api/v1/onboarding/router.py`, `schemas.py` (Create); `container.py`,
    `main.py` (Modify): `POST /api/v1/onboarding/contact`,
    `GET /api/v1/onboarding/status`.
9.  Fix the five test files that reuse `+919876543210` with a phone generator.
10. Tests: step order, parity, scope allow-list, equivalent-format collision.

## Phase 1b: Evidence and admin approval

**Status: DONE 2026-12-06.** See `work/phase-1b-log.md`.

Decisions:

*   `business_profiles` is created here (0004): tenant policy; platform SELECT
    and UPDATE; columns for address, PIN, state, country, role, `status`
    (`DRAFT → VERIFIED → SUSPENDED`), `geocode_status`, evidence fields.
    FK to `tenants`. Address, phone and PIN live only on this tenant-private
    table; other tenants read only the public `match_candidates` projection
    (Phase 2).
*   Evidence is typed fields: manufacturer, distributor, retailer: legal name and
    GSTIN (15 characters, format check only); farmer: land or FPO identifier.
    No document uploads, no government API.
*   Approval runs in a platform session and, in one transaction, sets
    `User.verification_status = KYC_VERIFIED`, `User.status = ACTIVE`,
    `BusinessProfile.status = VERIFIED`. Needs platform UPDATE policies on
    `users` and `business_profiles` (in 0004).
*   `REGISTRATION_REVIEW` is held by `PLATFORM_ADMIN` only (it already holds
    `frozenset(Permission)`).

Files: `domain/registry/profile.py`; `ReviewRegistrationUseCase`;
permissions `ONBOARDING_SUBMIT`, `REGISTRATION_REVIEW`; model and migration
`0004_business_profiles.py`; routes `POST /api/v1/onboarding/designation`,
`GET /api/v1/admin/registrations`, `POST /api/v1/admin/registrations/{id}/approve`
and `/reject`.

Verification: full 3-step flow on real Postgres and Redis; a pending user's
token is rejected on every non-onboarding route; approve is atomic; a normal
token cannot approve; resubmission after reject works and stops at 3.

## Phase 2: Geo registry, listings and search

**Status: DONE 2026-12-06.** See `work/phase-2-log.md`.

Decisions:

*   `listings(profile_id, tenant_id, product_category, available_kg, reserved_kg,
    unit)`, tenant-private (tenant policy). Search reads `match_candidates` only;
    no SQL ever joins `listings` for another tenant.
*   `match_candidates` stays public-verified readable. New write policies
    (migration 0005 replaces the platform and system INSERT policy):
    *   INSERT, UPDATE, DELETE for the owning tenant (`tenant_id = T`), with a
        `WITH CHECK` that `verification_status = 'VERIFIED'` only if an
        `business_profiles` row with `status='VERIFIED'` for that tenant and
        profile exists (the subquery is filtered by that table's own tenant
        policy, which the owner passes).
    *   INSERT, UPDATE, DELETE also for platform scope (approval and suspension
        write or delete rows).
    The listing use case rebuilds that tenant's rows **in the same transaction**
    as any listing change; the approval use case does the same from the platform
    session. A tenant may misstate its own stock; that harms only itself, and the
    reservation step re-checks against `listings`.
    Tests: a tenant cannot write rows for another tenant; a tenant with an
    unverified profile cannot write a VERIFIED row; suspension removes rows.
*   0005 drops `uq_match_candidates_profile` and adds
    `uq_match_candidates_profile_category` on `(tenant_id, profile_id,
    product_category)`. It uses `TRUNCATE match_candidates` (nothing writes the
    table today), because DELETE is filtered by FORCE RLS. Downgrade restores the
    old index and policy text.
*   Geocoder v1: `IGeocoder` with the static `pin_centroids.csv` adapter (source
    and licence recorded in the file header). `GeoCoordinates` rejects (0,0), NaN
    and out-of-India values. An unknown PIN leaves the profile `VERIFIED` with
    `geocode_status='FAILED'`: not searchable. No Nominatim and no admin list
    endpoint in this scope.
*   Interest vector: a constant `PRODUCT_CATEGORIES` tuple in
    `domain/catalog/matching.py`; a profile's vector is one-hot over it. S_nat in
    the code is `jurisdiction_score` (country match), not nationality. No
    taxonomy module.
*   Search is a B-tree bounding box plus the domain scorer. Ceiling about 100,000
    candidates; upgrade is PostGIS `ST_DWithin`.

Files: `domain/registry/*`, `GeoCoordinates`, `application/ports/geocoding.py`,
`infrastructure/geo/pin_centroids.py` and CSV, `application/registry/use_cases.py`
(`UpsertProfile`, `CreateListing`, `ProjectMatchCandidates`), models, migration
`0005_listings_match_policies.py`, SQL repositories, routes
`GET/PUT /api/v1/registry/profile`, `POST/GET /api/v1/registry/listings`; the
existing search router stays `api/v1/catalog/router.py`. Extend
`tests/acceptance/test_at003_matching.py`. `InMemoryCounterpartySearch` stays as
a test double.

Verification: approve a profile and add a listing, then search from a
**different tenant's session** returns it; unverified and suspended never
appear; unknown PIN is unsearchable; a leak test proves a search result exposes
only public fields (no phone, address, PIN); search time at 100,000 seeded
candidates is measured and recorded in the PR (target under 300 ms), not asserted.

## Phase 3: Contracts

### Aggregate rewrite (D1)

Fields: `buyer_tenant_id`, `seller_tenant_id`, `creator_tenant_id` (renamed from
`tenant_id` so it cannot be mistaken for the RLS tenant column),
`initiated_by` (`BUYER|SELLER`), `created_by_user_id`, `buyer_name`,
`seller_name` (snapshot of legal names at creation, so the counterparty's
identity survives later suspension and needs no cross-tenant read of `tenants`),
`locked_listing_id` (renamed from `locked_batch_id`). `buyer_id`/`seller_id`
are removed. Every actor check in `aggregate.py` and `use_cases.py` compares the
actor's tenant to a party, then checks the role permission. The creator must be
a VERIFIED business (policy); the counterparty is chosen by `seller_tenant_id`
from `match_candidates`, which only holds verified sellers.

### State by role (D4)

The state machine is unchanged. The API exposes:

| Action | Who | Result |
|---|---|---|
| create | either party | DRAFT |
| offer | the initiating party | OFFERED |
| accept | the non-initiating party | ACCEPTED |
| reject | the non-initiating party | CANCELLED, reservation released |
| cancel | either party, while DRAFT, OFFERED or ACCEPTED | CANCELLED, reservation released |

`ACTIVE` is legacy and unreachable. IN_TRANSIT, DELIVERED, FULFILLED, BREACHED,
the generic `TransitionContractUseCase` and amendment use cases are not exposed.
Each row has a unit test for both initiation directions.

### Reservation always runs in the seller's session (D8)

*   Seller-initiated: stock is reserved when the seller **offers**.
    Buyer-initiated: stock is reserved when the seller **accepts**. Either way
    the reserving request is the seller's, under plain tenant RLS.
*   `IInventoryLockPort` becomes `lock_listing(listing_id, contract_id,
    quantity_kg)` and `release(contract_id)` (the port today has only
    `lock_batch` and a `BatchLock`); `AcceptContractUseCase`, its command and
    their tests change accordingly.
*   `reservations(contract_id UNIQUE, listing_id, quantity_kg, status,
    buyer_tenant_id, seller_tenant_id)`: INSERT and UPDATE only when
    `seller_tenant_id = T`; SELECT for either party. Order inside the
    transaction: lock the contract row, `INSERT ... ON CONFLICT DO NOTHING`; only
    if a row was inserted run `UPDATE listings SET reserved_kg = reserved_kg + :q
    WHERE id = :id AND available_kg - reserved_kg >= :q`; zero rows updated rolls
    back with `INSUFFICIENT_STOCK` (409). Then rebuild the seller's
    `match_candidates` rows. Release is the mirror (decrement, set status).
*   Not in this scope: automatic expiry (no worker) and re-reservation on
    amendment. A reservation lives until reject, cancel or fulfilment work that
    is deferred.
*   `FOR UPDATE` skips rows that fail the UPDATE policy; the repository treats
    "no row" as 404.

### Persistence and policies (0006)

*   `IContractRepository` and `IContractReader`
    (`application/ports/repositories.py`): **replace** the `(tenant_id, id)`
    methods and the existing `list_for_participant(tenant_id, participant_id, …)`
    and `count_for_participant` with tenant-party versions
    (`get_for_participant`, `get_for_update_participant`, `list_for_participant`,
    `count_for_participant`). No `tenant_id =` predicate in SQL; RLS decides.
    Single implementation: `sqlalchemy_contracts.py`, tested against Postgres.
*   `contracts`: SELECT and UPDATE `USING (buyer_tenant_id = T OR seller_tenant_id = T)`;
    UPDATE `WITH CHECK` the same; INSERT `WITH CHECK (creator_tenant_id = T AND
    (buyer_tenant_id = T OR seller_tenant_id = T) AND EXISTS (verified
    business_profiles row for T))`; CHECK `buyer_tenant_id <> seller_tenant_id`
    and `creator_tenant_id IN (buyer_tenant_id, seller_tenant_id)`; FKs from both
    party columns to `tenants`. A small BEFORE UPDATE trigger rejects changes to
    `buyer_tenant_id`, `seller_tenant_id`, `creator_tenant_id` and `initiated_by`
    (kept despite the scope cuts: without it a participant could swap the other
    party for a third tenant). "Accept only by the non-initiator" is enforced in
    the use case only, and recorded as such.
*   `contract_versions`: INSERT-only; INSERT `WITH CHECK` that the party columns
    equal the parent's (composite FK to a unique `(id, buyer_tenant_id,
    seller_tenant_id)` on `contracts`); SELECT for either party; no UPDATE or
    DELETE policy.
*   `contract_events(contract_id, seq, prev_hash, hash, actor_tenant_id,
    actor_user_id, action, payload, occurred_at DEFAULT now(), buyer_tenant_id,
    seller_tenant_id)`: unique `(contract_id, seq)`; the same composite FK;
    INSERT `WITH CHECK (actor_tenant_id = T)` plus the party check; SELECT for
    either party; no UPDATE or DELETE policy. `seq` and `prev_hash` come from the
    contract row lock taken for every state change. `occurred_at` is the database
    clock. Either party can recompute the whole chain (verifier is a unit-tested
    function). `Contract.transition_to` emits `ContractEvent`s into this sink; the
    creator-tenant `AuditEvent` stamping in `aggregate.py` is removed.
*   The API returns events through an allow-list DTO (action, party role label,
    `occurred_at`, `payload.version` and `payload.state`); `actor_user_id`,
    `correlation_id` and raw payload are not returned to the counterparty.
    Ordering is `seq`.
*   Counterparty identity: `buyer_name` and `seller_name` snapshots; no read of
    `tenants` across tenants.

### Files

`domain/contracts/aggregate.py`, `state_machine.py` (read only), `events.py`;
`application/contracts/use_cases.py`, `dto.py`; `application/ports/repositories.py`,
`inventory.py`; `infrastructure/persistence/sqlalchemy_contracts.py`,
`sqlalchemy_inventory.py`, `sqlalchemy_contract_events.py` (Create);
models; migration `0006_contracts.py` (contracts, versions, reservations,
events, policies, trigger, indexes on `(buyer_tenant_id)`, `(seller_tenant_id)`,
`(contract_id, seq)`); permissions per role;
`api/v1/contracts/router.py`, `schemas.py` (Create): create, get, list, offer,
accept, reject, cancel, `GET /{id}/events`; `container.py`, `main.py`.

Tests: `tests/unit/test_contract_aggregate_tenants.py` (state-by-role, both
directions, verifier), `tests/integration/test_contracts_integration.py`,
`tests/acceptance/test_at_contract_cross_tenant.py`; rewrite AT001 to buyer,
seller, outsider.

### Verification

*   Buyer and seller read the same contract and its events; an outsider gets 404
    on every route including events.
*   A participant cannot change a party or hand the contract to a third tenant
    (trigger and WITH CHECK tests); a tenant cannot insert a contract between two
    other tenants; an unverified tenant cannot insert.
*   A tenant cannot insert a `contract_events` or `contract_versions` row for a
    contract it is not party to, and cannot update or delete any event.
*   Double accept and double offer yield one reservation and no double
    decrement; insufficient stock returns 409 and changes nothing.
*   A buyer cannot reserve or touch a listing.
*   Concurrent accept versus cancel: two-session test, no lost update, chain
    `seq` has no gap or duplicate.
*   `alembic downgrade` from 0006 to 0002 and back to head works.
*   The introspection test passes with every new table.

## Alternatives Considered

### A: Follow the paper's stack (Firestore + Supabase)
*   **Cons**: The paper moved to Firestore to avoid per-user post tables, a
    schema mistake rather than a SQL limit. A rewrite discards tested identity
    code and the RLS design.
*   **Rejected.**

### B: One tenant per user
*   **Cons**: Every contract becomes cross-tenant even inside one company.
*   **Rejected** for business-as-tenant. D6 is the known gap.

### C: Single-pass registration
*   **Cons**: Two OTPs in one request cannot work; a failed step loses all input.
*   **Rejected.**

### D: `SECURITY DEFINER` functions for cross-tenant writes
*   **Cons**: The runtime role owns tables under FORCE RLS, so definer gives no
    elevation; the fix is a role split, which is a larger change.
*   **Rejected** (D8); writes run in the owning tenant's session.

### E: Contract events in each actor's tenant chain
*   **Cons**: Needs a cross-tenant audit read policy that any tenant could abuse
    to forge entries, and a merged view that cannot be verified.
*   **Rejected** (D2).

## Non-Functional Requirements

*   **Privacy.** Phone, address and PIN are personal data under India's DPDP Act
    2023. Keep PII out of logs and event payloads; PII lives only on
    tenant-private tables; run the database in an Indian region; no third-party
    geocoder.
*   **Abuse.** Rate-limit OTP sends per phone, IP and account.
*   **Targets** (measured and recorded, not asserted): search under 300 ms at
    100,000 candidates; contract read under 100 ms; both with RLS on.
*   **Rollout.** Additive migrations with downgrades, except 0005 which
    truncates the (empty) `match_candidates` table and drops one unique index; the
    downgrade restores both definitions.
*   **Quality gates.** `ruff check`; `mypy` per `[tool.mypy]` in `pyproject.toml`
    with no new errors against the baseline tag; domain and application coverage
    at 80%. No worker process is needed, so `docker-compose.yml` is unchanged.

## Glossary

*   **S_geo, S_nat, S_int, S_total**: distance, jurisdiction (country match),
    interest scores and their weighted total, in `domain/catalog/matching.py`
    (`score_match`); the paper's Equations 1 to 5.
*   **GSTIN**: India's 15-character GST number. **FPO**: farmer producer
    organisation. **PIN**: 6-digit postal code. **E.164**: international phone
    format. **T**: the current request's tenant id (`app.tenant_id`).

## Deferred Designs (not in this plan)

*   **Contract feed.** Needs its own per-table RLS matrix, a viewer-verified
    source, denormalised party ids on posts, hidden-post handling in policy, and
    a ranking cursor on `(score, id)`.
*   **Lane work and market analyzer.** Blocked on their open questions; the
    smallest version of each is a nullable `lane_note` on a contract and a
    rule-based moving average.
*   **Shipment states, amendments, breach, reservation expiry, evidence
    documents and retention, multi-staff tenants.**

## Phase order and exit

Phase 0 → 1a → 1b → 2 → 3. A phase is done only when its Verification passes and
the Phase 0 tests are green with the phase's new tables. Migration order: 0003
onboarding, 0004 business profiles, 0005 listings and `match_candidates`
policies, 0006 contracts.

--------------------------------------------------------------------------------

*Drafted with EGM*
