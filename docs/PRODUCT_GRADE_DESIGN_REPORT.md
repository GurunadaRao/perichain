# PeriChain — Product-Grade Data, State & Application Management Design Report

- **Version:** 1.0
- **Date:** 23 November 2026
- **Status:** Design proposal for implementation Phases 2–6; Phase 1 code remains unchanged by this report
- **Audience:** Product owner, backend engineers, data engineers, reviewers, testers
- **Source of truth:** `docs/SRS.md`, `docs/ARCHITECTURE.md`, `docs/ACTION_PLAN.md`, `docs/RESEARCH_SYNTHESIS.md`, and the current source tree under `src/perichain/`

---

## 0. Executive summary

PeriChain is a multi-tenant control tower for perishable supply chains. Its core product idea is to reduce waste and supply-chain friction by combining five capabilities in one governed platform:

1. verified identity and tenant context,
2. permission-aware geospatial counterparty discovery,
3. formal, versioned digital contracts,
4. shipment and cold-chain telemetry with excursion detection, and
5. spoilage-risk intelligence with auditable mitigations.

The current Phase 1 implementation is a strong architectural foundation: Clean/Hexagonal layering is real, the domain layer is framework-free, ports and adapters are explicit, identity use cases are cohesive, JWT/OTP security policies are production-minded, and the API has correlation IDs, tenant middleware, RBAC, and a standard error envelope. However, the platform is not yet a product-grade data system:

- Only `tenants`, `users`, and `audit_events` are persisted.
- Tenant isolation is enforced in application code but not yet in the database through foreign keys and row-level security.
- The audit hash chain has no sequence number or serialization point, so concurrent appends can fork the chain.
- Contract, shipment, catalog, telemetry, excursion, alert, risk, and notification data have domain skeletons but no durable schema, repositories, use cases, or API.
- There is no transactional outbox, so state changes and side effects cannot yet be made consistent.
- Telemetry needs partitioning, authoritative deduplication, and retention from day one.
- The `AppServices` composition root is correct for Phase 1 but will become a god object if every future adapter is added flatly to it.

The target design in this report keeps the existing architecture and extends it with:

- bounded-context data ownership,
- tenant as a hard partition at API, query, database, cache, and object-storage levels,
- immutable ledgers for contract terms, state transitions, audit, and compliance evidence,
- state-machine-owned aggregates with optimistic concurrency and explicit guards,
- partitioned telemetry with Redis fast-path deduplication plus a database unique constraint as the authority,
- outbox-backed asynchronous processing for excursions, risk rescoring, and notifications,
- context-specific service bundles and use-case containers wired only through the composition root,
- CQRS-style read models for dashboards and matching, so command aggregates remain small and consistent,
- phased, backward-compatible migrations following the existing action plan.

No application code was changed while producing this report. The current recorded verification baseline remains the Phase 1 suite of 35 passing tests.

---

## 1. Analysis baseline

### 1.1 Core idea translated into data responsibilities

| Product capability | Data responsibility | Consistency requirement |
| :--- | :--- | :--- |
| Verified stakeholder identity | Tenants, users, roles, verification state, sessions | Strong consistency; non-enumerable failures; immutable audit |
| Discovery and matching | Profiles, locations, capability vectors, demand, supply | Read-optimized and explainable; eventually consistent read models |
| Digital contracts | Parties, immutable terms, versions, approvals, transitions | Strong consistency; optimistic/pessimistic concurrency; full audit |
| Shipment execution | Shipment timeline, reservations, devices, proof of delivery | Append-only events; idempotent milestones |
| Cold-chain telemetry | High-volume readings, deduplication, excursions, alerts | High ingestion throughput; deterministic idempotency; time partitioning |
| Risk intelligence | Commodity baselines, model versions, assessments, mitigations | Reproducible scoring; human approval for irreversible actions |
| Compliance and operations | Audit ledger, outbox, notifications, reports, metrics | Tamper evidence; at-least-once delivery with idempotent consumers |

### 1.2 Current implementation snapshot

| Layer | What exists today | Architectural implication |
| :--- | :--- | :--- |
| Domain | `common`, `identity`, `contracts`, `telemetry`, `risk` with pure entities, value objects, state machine, decay and mitigation logic | Excellent foundation; must stay framework-free |
| Application | Identity use cases, DTOs, policy, audit helper; ports for repositories, identity, telemetry, ML, storage | Ports are already the extension seam; add context-specific ports, not god interfaces |
| Infrastructure | SQLAlchemy models for tenants/users/audit sequences/audit events, SQL repositories, Redis/in-memory adapters, JWT/OTP/password adapters, Alembic baseline, RLS policies, non-superuser runtime DB role, Prometheus metrics and readiness probes | Identity persistence and tenant isolation are in place; workers, outbox and product-domain tables remain future work |
| API | Auth endpoints, health/readiness/metrics, correlation/tenant/logging/rate-limit middleware, permission-based RBAC, standard error envelope | Product endpoints should remain thin delegators to new use cases |
| Tests | 47 unit/integration/acceptance/E2E tests covering Phase 1, RLS, audit chains, RBAC, token/password behavior, atomicity and the full auth lifecycle | Keep this test discipline and extend acceptance coverage to AT-002..AT-015 and product domains |

### 1.3 Findings that must be addressed before product scale

1. **Tenant isolation is enforced in depth (resolved for identity tables).** Repositories filter by `tenant_id`; `tenants`, `users`, `audit_sequences` and `audit_events` have foreign keys, `FORCE ROW LEVEL SECURITY`, transaction-local `app.tenant_id`/`app.scope` settings, and a least-privilege runtime role that cannot bypass RLS. Product-domain tables still need the same treatment.

2. **The audit chain is concurrent-safe (resolved).** A per-tenant `audit_sequences` head row is locked with `SELECT ... FOR UPDATE`; appends validate monotonic sequence and `previous_hash`, with unique `(tenant_id, sequence)` and `hash` indexes as database backstops.

3. **Email identity is globally unique today.** `uq_users_email_global` and `get_by_email()` support a simple prototype login. For a real multi-tenant product this couples all tenants to one email namespace and creates account-enumeration pressure. Prefer tenant-qualified identity with an optional separately governed global login index.

4. **Cross-tenant contracts need a party model.** The current `Contract` has `tenant_id`, `buyer_id`, and `seller_id` as plain UUIDs. A marketplace contract between two tenant organizations needs explicit `contract_parties` with tenant, profile, role, signature, and approval status.

5. **Domain skeletons are not yet executable workflows.** Contract, telemetry, and risk logic exist as pure domain code, but there are no tables, repositories, workers, or use cases to persist and orchestrate them.

6. **Telemetry needs a physical data design.** A single unrestricted table will not satisfy 200+ events/sec, retention, and query latency targets. It needs range partitioning, bounded indexes, deduplication, and rollups.

7. **Side effects are not durable.** Excursion detection, alerting, risk rescoring, and notifications must be emitted from the same transaction as the state change via an outbox, then delivered at least once to idempotent consumers.

8. **Object storage is designed but not materialized.** `IObjectStore` exists with tenant-scoped key intent, but evidence objects need metadata rows, retention, checksum, and presigned download authorization.

9. **Readiness is shallow.** `/readyz` currently returns a static response. Product operations require real DB, Redis, queue, and object-storage checks with timeouts and caching.

10. **Money precision must be enforced in storage.** The `Money` value object uses `Decimal`; the database must use `NUMERIC`, never `FLOAT`, for prices, penalties, and quantities.

---

## 2. Target architecture and design principles

### 2.1 Non-negotiables

1. **Domain purity:** `domain/` imports no FastAPI, SQLAlchemy, Redis, HTTP, or settings modules.
2. **Use-case isolation:** one application use case orchestrates one business workflow and depends only on ports.
3. **Tenant isolation by default:** every tenant-owned row has `tenant_id`; every query is scoped; RLS is the second line of defense.
4. **Immutable history:** terms, state transitions, audit events, telemetry, and compliance evidence are append-only.
5. **Explicit state machines:** aggregates reject illegal transitions with machine-readable errors mapped to HTTP 409.
6. **Idempotency:** every mutable command and ingestion path has a deterministic key or version check.
7. **Outbox over dual writes:** business state, audit event, and outbox event commit in one transaction.
8. **Bounded read models:** dashboards and matching read denormalized projections, not live cross-aggregate joins.
9. **Secrets never in logs or errors:** already true in Phase 1; preserve it in workers and projections.
10. **Observable by default:** correlation ID flows from HTTP to audit rows, outbox payloads, workers, and logs.

### 2.2 Bounded contexts and data ownership

| Context | Owns | Publishes | Consumes |
| :--- | :--- | :--- | :--- |
| Identity & Tenancy | tenants, users, sessions, roles, verification challenges audit | `UserRegistered`, `UserVerified`, `TenantSuspended` | nothing |
| Business Registry | business profiles, certifications, service areas, reliability snapshots | `ProfileVerified`, `ReliabilityUpdated` | identity events |
| Catalog & Inventory | products, batches, demand requirements, reservations | `BatchCreated`, `BatchReserved`, `DemandPublished` | profile verification |
| Matching | candidate projections, capability vectors, score explanations | `MatchRequested`, `CandidateRanked` | registry, catalog, demand read models |
| Contracts | contracts, parties, term versions, transitions, amendments, approvals | `ContractAccepted`, `ContractActivated`, `ContractDisputed` | catalog availability, profile verification |
| Shipments | shipments, timeline, devices, POD, exceptions, disputes | `ShipmentDispatched`, `ShipmentDelivered`, `ShipmentExceptionRaised` | contract activation, batch reservation |
| Telemetry | telemetry readings, excursions, alerts, dedup keys | `TelemetryIngested`, `ExcursionDetected`, `AlertRaised` | shipment/device registry |
| Risk Intelligence | commodity profiles, model registry, assessments, mitigations | `RiskScored`, `MitigationRecommended`, `MitigationExecuted` | telemetry, shipment, contract thresholds |
| Notifications | notification center, delivery attempts, preferences | `NotificationDelivered`, `DeliveryFailed` | outbox events from all contexts |
| Audit & Compliance | audit chain, audit events, compliance report snapshots | `AuditAppended`, `ReportGenerated` | all state transitions |
| Platform Operations | feature flags, rate-limit config, health state, metrics registry | `FeatureFlagChanged` | configuration sources |

**Rule:** a context may reference another context's ID, but it must not own or directly update that context's tables. Cross-context effects happen through commands, events, or read models.

### 2.3 Layer and dependency rules

```
API layer
  - Pydantic request/response schemas
  - correlation, tenant, RBAC, rate-limit middleware
  - delegates to use-case bundles; contains no business rules

Application layer
  - commands, queries, DTOs, policies, ports
  - one use case = one workflow + one transaction boundary
  - no SQLAlchemy, Redis, FastAPI, or settings imports

Domain layer
  - entities, aggregates, value objects, state machines, domain services
  - zero external dependencies
  - owns invariants and transition rules

Infrastructure layer
  - SQLAlchemy models, repositories, RLS session handling
  - Redis, MinIO/S3, workers, ML runtimes, metrics, observability
  - implements application ports and is injected at startup
```

This preserves SRP, OCP, LSP, ISP, and DIP from the existing architecture document: routers stay thin, strategies are behind protocols, in-memory adapters remain behaviorally equivalent, read and write ports stay separate, and high-level policy never imports infrastructure.

### 2.4 Data consistency model

- **Strong consistency:** identity, contract transitions, shipment transitions, inventory reservations, audit chain append, POD recording.
- **Eventual consistency:** matching projections, dashboards, notifications, model retraining, analytics aggregates.
- **At-least-once delivery:** queue and outbox consumers; all consumers use deduplication keys.
- **No distributed transactions:** sagas/process managers coordinate multi-step workflows with compensating actions.

---

## 3. Target data schema

### 3.1 Storage conventions

| Convention | Decision |
| :--- | :--- |
| Identifiers | UUID. UUIDv7 preferred for new high-volume tables because it is time-sortable; existing UUIDv4 data remains valid. |
| Timestamps | `timestamptz`, UTC everywhere. Server-generated `created_at`; application-supplied event time separated from `recorded_at`. |
| Money and quantity | `NUMERIC(14,2)` for money, `NUMERIC(14,3)` for kg; never floating point. |
| Enumerated values | `text` plus `CHECK` constraints or lookup tables, not native PostgreSQL enum types, so expansion stays low-friction. |
| Tenancy | `tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT` on every tenant-owned table. |
| Concurrency | `version BIGINT NOT NULL DEFAULT 1` on mutable aggregates; update with expected version. |
| JSON | `jsonb` for bounded, versioned metadata; critical fields remain first-class columns for constraints and indexes. |
| Append-only rows | No application `UPDATE` or `DELETE`; privileges and triggers enforce this where practical. |
| Soft deletion | `status`/`deleted_at` for business entities; append-only ledgers are never deleted. |
| PII | email, phone, full name, address, and evidence media are classified; logs never contain raw values. |
| Partitioning | Telemetry and high-volume event tables partitioned by time; archive older partitions to cold storage. |

### 3.2 Logical schema map

```mermaid
erDiagram
    TENANTS ||--o{ USERS : owns
    TENANTS ||--o{ BUSINESS_PROFILES : owns
    TENANTS ||--o{ AUDIT_EVENTS : scopes
    USERS ||--o{ AUTH_SESSIONS : has
    BUSINESS_PROFILES ||--o{ PRODUCT_BATCHES : lists
    PRODUCTS ||--o{ PRODUCT_BATCHES : classified_as
    BUSINESS_PROFILES ||--o{ DEMAND_REQUIREMENTS : publishes
    CONTRACTS ||--o{ CONTRACT_PARTIES : involves
    CONTRACTS ||--o{ CONTRACT_TERM_VERSIONS : versioned_by
    CONTRACTS ||--o{ CONTRACT_TRANSITIONS : transitioned_by
    CONTRACTS ||--o{ SHIPMENTS : fulfilled_by
    SHIPMENTS ||--o{ SHIPMENT_EVENTS : timeline
    SHIPMENTS ||--o{ TELEMETRY_EVENTS : measured_by
    SHIPMENTS ||--o{ EXCURSIONS : experiences
    EXCURSIONS ||--o{ ALERTS : raises
    SHIPMENTS ||--o{ RISK_ASSESSMENTS : scored_by
    RISK_ASSESSMENTS ||--o{ MITIGATION_ACTIONS : recommends
    CONTRACTS ||--o{ OUTBOX_EVENTS : emits
    SHIPMENTS ||--o{ OUTBOX_EVENTS : emits
```

### 3.3 Identity and tenancy schema

**Purpose:** establish the security boundary, authentication sessions, and stakeholder identity.

| Table | Key columns | Constraints / indexes | Notes |
| :--- | :--- | :--- | :--- |
| `tenants` | `id`, `slug`, `name`, `status`, `settings`, `trial_ends_at`, `version` | UNIQUE `slug`; index `status` | `slug` supports tenant-qualified login and subdomain routing |
| `users` | `id`, `tenant_id`, `email_normalized`, `phone_e164`, `full_name`, `country`, `role`, `status`, `verification_status`, `password_hash`, `failed_login_attempts`, `locked_until`, `version` | UNIQUE `(tenant_id, email_normalized)`; index `(tenant_id, status, role)` | Replace global email uniqueness with tenant-scoped identity |
| `global_user_identifiers` | `email_normalized`, `tenant_id`, `user_id`, `is_primary` | UNIQUE `email_normalized` if global login is chosen | Optional compatibility index; never used as an authorization scope by itself |
| `role_permissions` | `role`, `permission` | PK `(role, permission)` | Policy data, not business data; enables deny-by-default expansion |
| `user_role_assignments` | `tenant_id`, `user_id`, `role`, `granted_by`, `granted_at` | PK `(user_id, role)` | Supports future multi-role users; current single role can be dual-written |
| `auth_sessions` | `id`, `tenant_id`, `user_id`, `family_id`, `status`, `created_at`, `last_used_at`, `expires_at` | index `(tenant_id, user_id, status)` | Durable session root; Redis remains the hot-path cache |
| `refresh_tokens` | `id`, `session_id`, `tenant_id`, `user_id`, `digest`, `sequence_no`, `status`, `expires_at`, `replaced_by`, `revoked_at` | UNIQUE `digest`; index `(session_id, sequence_no)` | Store digest only; rotation creates a new row and marks old row `ROTATED` |
| `verification_challenges` | `id`, `tenant_id`, `user_id`, `channel`, `destination`, `digest`, `expires_at`, `attempts`, `status` | index `(tenant_id, user_id, channel, status)` | Audit trail for OTP issuance/outcome; active challenge state may live in Redis |
| `business_profiles` | `id`, `tenant_id`, `legal_name`, `stakeholder_type`, `address`, `geo`, `capacity_kg`, `verification_status`, `reliability_score`, `version` | index `(tenant_id, stakeholder_type, verification_status)` | Registry aggregate; owner of matching and contract identity |
| `profile_certifications` | `id`, `tenant_id`, `profile_id`, `certificate_type`, `issuer`, `issued_at`, `expires_at`, `object_key`, `status` | index `(profile_id, expires_at)` | Evidence metadata; bytes live in object storage |

**Representative DDL fragment — tenant-safe users:**

```sql
CREATE TABLE users (
    id                  uuid PRIMARY KEY,
    tenant_id           uuid NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
    email_normalized    text NOT NULL,
    phone_e164          text NOT NULL,
    full_name           text NOT NULL,
    country             char(2) NOT NULL,
    role                text NOT NULL,
    status              text NOT NULL,
    verification_status text NOT NULL,
    password_hash       text NOT NULL,
    failed_login_attempts integer NOT NULL DEFAULT 0,
    locked_until        timestamptz NULL,
    version             bigint NOT NULL DEFAULT 1,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_users_tenant_email UNIQUE (tenant_id, email_normalized),
    CONSTRAINT uq_users_tenant_phone UNIQUE (tenant_id, phone_e164),
    CONSTRAINT ck_users_email_norm CHECK (email_normalized = lower(email_normalized)),
    CONSTRAINT ck_users_status CHECK (status IN ('PENDING_VERIFICATION','ACTIVE','SUSPENDED','DEACTIVATED'))
);

CREATE INDEX ix_users_tenant_status_role ON users (tenant_id, status, role);
ALTER TABLE users ENABLE ROW LEVEL SECURITY;

CREATE POLICY users_tenant_isolation ON users
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid);
```

**Migration note:** current failed-login audit for an unknown subject uses `SYSTEM_TENANT_ID = uuid.UUID(int=0)`. Before adding the FK, seed a real `system` tenant row or allow a explicitly governed null-tenant audit partition. Do not silently drop the FK to accommodate it.

### 3.4 Catalog, inventory, and matching schema

**Purpose:** publish supply and demand, reserve stock atomically, and support explainable discovery.

| Table | Key columns | Constraints / indexes | Notes |
| :--- | :--- | :--- | :--- |
| `products` | `id`, `tenant_id`, `sku`, `name`, `category`, `uom`, `shelf_life_days`, `q10`, `temp_min_c`, `temp_max_c`, `status` | UNIQUE `(tenant_id, sku)` | Product master; commodity profile can be tenant-overridden |
| `product_batches` | `id`, `tenant_id`, `product_id`, `owner_profile_id`, `lot_code`, `quantity_kg`, `available_kg`, `harvested_at`, `expires_at`, `geo`, `status`, `version` | CHECK `available_kg <= quantity_kg`; UNIQUE `(tenant_id, lot_code)` | Inventory source of truth |
| `demand_requirements` | `id`, `tenant_id`, `buyer_profile_id`, `product_id`, `quantity_kg`, `delivery_window_start`, `delivery_window_end`, `grade`, `temp_min_c`, `temp_max_c`, `status`, `version` | index `(tenant_id, status, product_id)` | Buyer requirement |
| `inventory_reservations` | `id`, `tenant_id`, `batch_id`, `contract_id`, `quantity_kg`, `status`, `expires_at`, `version` | CHECK `quantity_kg > 0`; partial UNIQUE active reservation per batch/contract | Prevents overselling during dispatch |
| `profile_capability_vectors` | `tenant_id`, `profile_id`, `capability_code`, `weight`, `embedding vector(1536)` | PK `(tenant_id, profile_id, capability_code)` | Uses already-enabled pgvector; read-model quality, not source of truth |
| `match_score_explanations` | `id`, `tenant_id`, `demand_id`, `candidate_profile_id`, `s_total`, `s_geo`, `s_nat`, `s_int`, `factors jsonb`, `computed_at` | index `(tenant_id, demand_id, s_total DESC)` | Stores transparent explanation per the research equations |

**Key rules:**

- Batch decrement and reservation creation occur in one transaction with `SELECT ... FOR UPDATE` on the batch row.
- Matching reads only `VERIFIED` profiles and available batches; it never exposes another tenant's private identifiers.
- Scoring weights come from a `MatchingPolicy` value object in the application layer, not from SQL constants in a router.
- Haversine remains pure domain logic; PostGIS or bounding-box SQL is only a prefilter adapter.

### 3.5 Contract schema

**Purpose:** formalize agreements between parties, potentially across tenants, with immutable terms and deterministic lifecycle.

| Table | Key columns | Constraints / indexes | Notes |
| :--- | :--- | :--- | :--- |
| `contracts` | `id`, `tenant_id`, `state`, `current_version`, `commodity`, `quantity_kg`, `price_per_kg`, `currency`, `delivery_window_start`, `delivery_window_end`, `version` | index `(tenant_id, state, created_at DESC)` | Snapshot of current aggregate state; `tenant_id` is creating/owning tenant |
| `contract_parties` | `contract_id`, `tenant_id`, `profile_id`, `party_role`, `signature_status`, `signed_at` | PK `(contract_id, tenant_id, profile_id, party_role)`; index `(tenant_id, contract_id)` | Authorization scope for cross-tenant access |
| `contract_term_versions` | `contract_id`, `version_no`, `terms jsonb`, `terms_hash`, `created_by_user_id`, `change_reason`, `created_at` | PK `(contract_id, version_no)`; UNIQUE `(contract_id, terms_hash)` | Append-only; mirrors `ContractVersion` domain type |
| `contract_transitions` | `id`, `tenant_id`, `contract_id`, `from_state`, `to_state`, `actor_user_id`, `reason`, `correlation_id`, `occurred_at`, `audit_event_id` | index `(contract_id, occurred_at)` | Append-only transition log |
| `contract_amendments` | `id`, `tenant_id`, `contract_id`, `proposed_version`, `state`, `proposed_by`, `reason`, `created_at` | index `(contract_id, state)` | `PROPOSED -> APPROVED/REJECTED -> APPLIED` |
| `amendment_approvals` | `amendment_id`, `tenant_id`, `profile_id`, `decision`, `decided_at` | PK `(amendment_id, profile_id)` | Mutual approval gate |
| `contract_compliance_results` | `id`, `tenant_id`, `contract_id`, `shipment_id`, `on_time`, `quantity_match`, `grade_match`, `excursion_hours`, `penalty_amount`, `evaluated_at` | UNIQUE `(contract_id, shipment_id)` | Consumed by settlement and dispute workflows |

**Storage rules:**

- `tenant_id` on `contracts` is not sufficient for access control. A user may read a contract when a `contract_parties` row exists for their tenant and profile. RLS and repository queries must both apply this rule.
- Term versions are immutable. Amendments create a new version and require approval from every required party before `active_version` advances.
- Contract state updates use optimistic version checks; acceptance and dispute closure may additionally lock the contract row.
- Every transition writes `contract_transitions`, `audit_events`, and an `outbox_events` row in the same transaction.

### 3.6 Shipment schema

**Purpose:** execute the contract, maintain an append-only timeline, and capture proof of delivery.

| Table | Key columns | Constraints / indexes | Notes |
| :--- | :--- | :--- | :--- |
| `shipments` | `id`, `tenant_id`, `contract_id`, `batch_id`, `carrier_profile_id`, `origin_geo`, `destination_geo`, `state`, `planned_pickup_at`, `planned_delivery_at`, `dispatched_at`, `delivered_at`, `closed_at`, `version` | index `(tenant_id, state, planned_delivery_at)`; index `contract_id` | Fulfilment aggregate |
| `shipment_events` | `id`, `tenant_id`, `shipment_id`, `event_type`, `occurred_at`, `recorded_at`, `actor_user_id`, `geo`, `metadata jsonb`, `correlation_id` | index `(shipment_id, occurred_at)` | Append-only timeline per FR-SHP-003 |
| `devices` | `id`, `tenant_id`, `device_code`, `shipment_id`, `status`, `last_seen_at` | UNIQUE `(tenant_id, device_code)` | Device registry for telemetry validation |
| `proof_of_deliveries` | `id`, `tenant_id`, `shipment_id`, `received_kg`, `grade`, `condition`, `inspection_result`, `object_keys jsonb`, `recorded_by`, `idempotency_key`, `recorded_at` | UNIQUE `(tenant_id, shipment_id, idempotency_key)` | Idempotent POD capture |
| `shipment_exceptions` | `id`, `tenant_id`, `shipment_id`, `exception_type`, `severity`, `state`, `opened_at`, `resolved_at` | partial index on active exceptions | Feeds contract dispute workflow |
| `disputes` | `id`, `tenant_id`, `contract_id`, `shipment_id`, `reason`, `state`, `raised_by`, `raised_at`, `resolved_at` | index `(tenant_id, state, raised_at)` | Links quality/excursion evidence to settlement |
| `dispute_evidence` | `id`, `tenant_id`, `dispute_id`, `evidence_type`, `object_key`, `hash_sha256`, `submitted_by`, `submitted_at` | index `dispute_id` | Evidence metadata only; bytes in object storage |

### 3.7 Telemetry, excursions, and alerts schema

**Purpose:** ingest 200+ events/sec, deduplicate deterministically, detect excursions, and raise deduplicated alerts.

| Table | Key columns | Constraints / indexes | Notes |
| :--- | :--- | :--- | :--- |
| `telemetry_events` | `tenant_id`, `event_id`, `shipment_id`, `device_id`, `recorded_at`, `received_at`, `temperature_c`, `humidity_percent`, `latitude`, `longitude`, `battery_percent`, `source`, `deduplication_key`, `ingestion_batch_id` | PK `(tenant_id, recorded_at, event_id)`; UNIQUE `(tenant_id, recorded_at, deduplication_key)`; index `(tenant_id, shipment_id, recorded_at DESC)` | Range-partitioned by `recorded_at` |
| `telemetry_ingestion_batches` | `id`, `tenant_id`, `batch_key`, `event_count`, `accepted_count`, `duplicate_count`, `status`, `received_at` | UNIQUE `(tenant_id, batch_key)` | Audit and observability for batch submissions |
| `excursions` | `id`, `tenant_id`, `shipment_id`, `contract_version_id`, `threshold_min_c`, `threshold_max_c`, `started_at`, `ended_at`, `peak_temperature_c`, `severity`, `state` | partial UNIQUE `(tenant_id, shipment_id) WHERE state = 'ACTIVE'` | One active excursion per shipment |
| `alerts` | `id`, `tenant_id`, `shipment_id`, `excursion_id`, `risk_assessment_id`, `alert_type`, `severity`, `state`, `deduplication_key`, `escalation_level`, `assigned_to`, `created_at`, `resolved_at` | UNIQUE `(tenant_id, deduplication_key)`; index `(tenant_id, state, severity, created_at DESC)` | Deduplicated alert lifecycle |
| `alert_escalations` | `id`, `tenant_id`, `alert_id`, `from_level`, `to_level`, `reason`, `occurred_at`, `actor_user_id` | index `(alert_id, occurred_at)` | Multi-tier escalation history |
| `notification_deliveries` | `id`, `tenant_id`, `alert_id`, `channel`, `recipient_ref`, `status`, `attempts`, `next_attempt_at`, `provider_reference`, `created_at` | index `(status, next_attempt_at)` | Retry and dead-letter tracking |

**Representative DDL fragment — partitioned telemetry:**

```sql
CREATE TABLE telemetry_events (
    tenant_id          uuid NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
    event_id           uuid NOT NULL,
    shipment_id        uuid NOT NULL,
    device_id          text NOT NULL,
    recorded_at        timestamptz NOT NULL,
    received_at        timestamptz NOT NULL DEFAULT now(),
    temperature_c      numeric(6,2) NOT NULL,
    humidity_percent   numeric(5,2) NOT NULL,
    latitude           numeric(9,6) NULL,
    longitude          numeric(9,6) NULL,
    battery_percent    numeric(5,2) NULL,
    source             text NOT NULL,
    deduplication_key  text NOT NULL,
    ingestion_batch_id uuid NULL,
    PRIMARY KEY (tenant_id, recorded_at, event_id)
) PARTITION BY RANGE (recorded_at);

CREATE UNIQUE INDEX uq_telemetry_dedup
    ON telemetry_events (tenant_id, recorded_at, deduplication_key);

CREATE INDEX ix_telemetry_shipment_time
    ON telemetry_events (tenant_id, shipment_id, recorded_at DESC);

CREATE TABLE telemetry_events_2026_11
    PARTITION OF telemetry_events
    FOR VALUES FROM ('2026-11-01T00:00:00Z') TO ('2026-12-01T00:00:00Z');
```

**Ingestion algorithm:**

1. API validates the batch and computes `deduplication_key` in the domain.
2. Redis `SETNX` with `TELEMETRY_DEDUP_TTL_SECONDS` rejects hot duplicates immediately.
3. Accepted events are enqueued with `tenant_id`, `correlation_id`, and batch ID.
4. Worker inserts into `telemetry_events`; the unique index is the authoritative duplicate guard.
5. Worker evaluates excursions against the contract temperature snapshot, upserts `excursions`, raises deduplicated `alerts`, writes an outbox event, and commits once.
6. Duplicate deliveries are acked as success without re-triggering alerts.

### 3.8 Risk intelligence schema

**Purpose:** make every risk score reproducible, explainable, and reviewable.

| Table | Key columns | Constraints / indexes | Notes |
| :--- | :--- | :--- | :--- |
| `commodity_profiles` | `commodity_code`, `tenant_id`, `baseline_shelf_life_days`, `reference_temp_c`, `q10`, `temp_min_c`, `temp_max_c`, `humidity_min`, `humidity_max` | PK `(tenant_id, commodity_code)` | Tenant overrides allowed; platform defaults seeded |
| `model_registry` | `name`, `version`, `algorithm`, `artifact_uri`, `input_schema_hash`, `trained_at`, `status`, `metrics jsonb` | PK `(name, version)` | Model governance per FR-RSK-005 |
| `risk_assessments` | `id`, `tenant_id`, `shipment_id`, `model_name`, `model_version`, `input_hash`, `probability`, `risk_category`, `remaining_shelf_life_days`, `confidence`, `explanation`, `computed_at`, `superseded_by` | index `(shipment_id, computed_at DESC)` | Immutable; new scoring inserts a new row |
| `mitigation_actions` | `id`, `tenant_id`, `shipment_id`, `risk_assessment_id`, `action_type`, `rationale`, `requires_human_approval`, `status`, `approved_by`, `approved_at`, `executed_at`, `estimated_waste_cost_avoided_pct` | index `(tenant_id, status, created_at)` | Mirrors `MitigationEngine` output; irreversible actions need approval |
| `waste_avoidance_snapshots` | `id`, `tenant_id`, `shipment_id`, `baseline_cost`, `estimated_avoided_cost`, `method`, `computed_at` | index `shipment_id` | Feeds FR-ANL-003 dashboards |

### 3.9 Outbox, audit, and compliance schema

**Purpose:** guarantee durable side effects and tamper-evident history.

| Table | Key columns | Constraints / indexes | Notes |
| :--- | :--- | :--- | :--- |
| `outbox_events` | `id`, `tenant_id`, `aggregate_type`, `aggregate_id`, `event_type`, `payload jsonb`, `correlation_id`, `occurred_at`, `published_at`, `status`, `attempts`, `last_error_code` | partial index `(status, occurred_at) WHERE published_at IS NULL` | Written in the business transaction; publisher flips status |
| `audit_chains` | `tenant_id`, `last_sequence_no`, `last_hash`, `version` | PK `tenant_id` | Serialization point for appends |
| `audit_events` | `event_id`, `tenant_id`, `sequence_no`, `actor_user_id`, `action`, `entity_type`, `entity_id`, `correlation_id`, `occurred_at`, `previous_hash`, `payload jsonb`, `hash` | UNIQUE `(tenant_id, sequence_no)`; UNIQUE `(tenant_id, hash)`; index `(tenant_id, occurred_at DESC)` | Append-only ledger |
| `compliance_reports` | `id`, `tenant_id`, `report_type`, `period_start`, `period_end`, `status`, `payload_hash`, `object_key`, `generated_by`, `generated_at` | UNIQUE `(tenant_id, report_type, period_start, period_end)` | FSSAI/DPDP evidence export |

**Representative DDL fragment — concurrent-safe audit chain:**

```sql
CREATE TABLE audit_chains (
    tenant_id        uuid PRIMARY KEY REFERENCES tenants(id) ON DELETE RESTRICT,
    last_sequence_no bigint NOT NULL DEFAULT 0,
    last_hash        text NOT NULL,
    version          bigint NOT NULL DEFAULT 1
);

CREATE TABLE audit_events (
    event_id        uuid PRIMARY KEY,
    tenant_id       uuid NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
    sequence_no     bigint NOT NULL,
    actor_user_id   uuid NULL,
    action          text NOT NULL,
    entity_type     text NOT NULL,
    entity_id       uuid NULL,
    correlation_id  text NOT NULL,
    occurred_at     timestamptz NOT NULL DEFAULT now(),
    previous_hash   text NOT NULL,
    payload         jsonb NOT NULL DEFAULT '{}'::jsonb,
    hash            text NOT NULL,
    CONSTRAINT uq_audit_tenant_sequence UNIQUE (tenant_id, sequence_no),
    CONSTRAINT uq_audit_tenant_hash UNIQUE (tenant_id, hash)
);
```

**Append protocol:**

1. Begin transaction.
2. `SELECT ... FROM audit_chains WHERE tenant_id = :tenant_id FOR UPDATE`.
3. Read `last_sequence_no` and `last_hash`.
4. Build `AuditEvent` with `sequence_no = last_sequence_no + 1` and `previous_hash = last_hash`.
5. Insert `audit_events`; update `audit_chains`.
6. Commit. On conflict, retry the whole use case.

This is a deliberate, bounded serialization point per tenant. It is far cheaper than serializing the whole database and is required for legally credible hash chaining.

### 3.10 Indexing, partitioning, and retention plan

| Data set | Strategy | Rationale |
| :--- | :--- | :--- |
| users | unique `(tenant_id, email_normalized)`, index `(tenant_id, status, role)` | Login and RBAC hot paths |
| contracts | index `(tenant_id, state, created_at DESC)`, `(buyer_profile_id)`, `(seller_profile_id)` | List views and participant lookup |
| contract_parties | index `(tenant_id, contract_id)` and `(profile_id, contract_id)` | RLS and participant authorization |
| shipments | index `(tenant_id, state, planned_delivery_at)` | Operational dashboard |
| telemetry | monthly range partitions; `(tenant_id, shipment_id, recorded_at DESC)`; BRIN on `recorded_at` | 200+ events/sec and time-window queries |
| excursions/alerts | partial unique active excursion; index `(tenant_id, state, severity, created_at DESC)` | Dedup and triage |
| outbox | partial index on unpublished rows | Efficient publisher polling |
| audit | unique `(tenant_id, sequence_no)`, index `(tenant_id, occurred_at DESC)` | Chain verification and reports |
| raw telemetry retention | 90 days hot, 12 months warm rollups, then archive | Balances SLO cost and compliance needs |
| audit retention | retain for the contractual/legal period; never delete from application role | Non-repudiation |

### 3.11 Tenant isolation enforcement layers

1. **API:** token claims provide `tenant_id`; request-scoped `TenantContext` is immutable.
2. **Application:** every tenant-aware port method takes `tenant_id` explicitly.
3. **Repository:** every query includes `tenant_id`; save methods reject tenant reassignment.
4. **Database:** RLS policies plus FKs; transaction sets `SET LOCAL app.tenant_id = ...`.
5. **Cache:** all keys are prefixed with `tenant_id`, for example `auth:refresh:{tenant_id}:...` and `otp:{tenant_id}:...`.
6. **Object storage:** keys are `/{tenant_id}/{entity_type}/{entity_id}/{filename}`; no public bucket listing.
7. **Logs and metrics:** include `tenant_id` but never raw PII; never log tokens, OTP codes, passwords, or evidence bytes.
8. **Cross-tenant contracts:** access is granted only through `contract_parties` rows for the authenticated tenant and profile.
9. **Platform admin:** use an explicit, audited platform scope; do not rely on a blanket RLS bypass in normal application code.
10. **Tests:** AT-001 must run against real PostgreSQL with RLS enabled, not only in-memory repositories.

---

## 4. State management

### 4.1 State ownership pattern

Every stateful aggregate follows the same pattern:

```
Command -> UseCase -> Aggregate.load -> invariant + transition guard
        -> Aggregate.mutate -> Repository.save
        -> AuditEvent.append + OutboxEvent.append -> single commit
        -> Worker/Projector -> read model / notification / downstream command
```

- The aggregate owns legal transitions in the domain layer.
- The persistence model stores only the current snapshot and version.
- The transition log stores history.
- The outbox stores integration facts.
- Read models are disposable projections; they can be rebuilt from events or snapshots.

### 4.2 Core state machines

#### 4.2.1 User verification and account state

```mermaid
stateDiagram-v2
    [*] --> PENDING_VERIFICATION
    PENDING_VERIFICATION --> PHONE_VERIFIED: phone OTP verified
    PENDING_VERIFICATION --> ACTIVE: email OTP verified
    PHONE_VERIFIED --> KYC_VERIFIED: KYC approved
    PENDING_VERIFICATION --> KYC_VERIFIED: KYC approved
    KYC_VERIFIED --> ACTIVE: account activated
    PENDING_VERIFICATION --> REJECTED: KYC rejected
    ACTIVE --> SUSPENDED: admin or fraud hold
    SUSPENDED --> ACTIVE: admin reinstatement
    ACTIVE --> DEACTIVATED: offboarding
```

**Guards:** no contract participation until status is `ACTIVE`, contact channels are verified, and verification status is at least `PHONE_VERIFIED`. This matches `User.can_transact()` in the current domain.

#### 4.2.2 Contract lifecycle

```mermaid
stateDiagram-v2
    [*] --> DRAFT
    DRAFT --> NEGOTIATING: counteroffer or revision
    NEGOTIATING --> NEGOTIATING: mutual revisions
    DRAFT --> ACTIVE: direct acceptance
    NEGOTIATING --> ACTIVE: mutual acceptance
    DRAFT --> CANCELLED: cancel draft
    NEGOTIATING --> CANCELLED: reject terms
    ACTIVE --> IN_TRANSIT: shipment dispatched
    ACTIVE --> CANCELLED: cancellation before dispatch
    IN_TRANSIT --> DELIVERED: POD confirmed
    DELIVERED --> SETTLED: settlement cleared
    DELIVERED --> DISPUTED: quality or excursion dispute
    DISPUTED --> RESOLVED: dispute resolved
    DISPUTED --> CANCELLED: dispute cancellation
    RESOLVED --> SETTLED: final settlement
    SETTLED --> [*]
    CANCELLED --> [*]
```

This matches the current `ContractStateMachine` and extends it with persistence, approvals, and audit. Key guards:

| Transition | Guard | Side effects |
| :--- | :--- | :--- |
| `DRAFT -> NEGOTIATING` | terms changed by a party | new term version, audit, outbox |
| `NEGOTIATING/ACTIVE` | required party signatures present | lock batch/reservation, audit, outbox |
| `ACTIVE -> IN_TRANSIT` | shipment dispatched and batch reserved | audit, fulfillment event |
| `IN_TRANSIT -> DELIVERED` | POD idempotency key accepted | compliance evaluation, audit |
| `DELIVERED -> DISPUTED` | grade/quantity/excursion evidence exists | dispute created, audit |
| `RESOLVED/DELIVERED -> SETTLED` | no unresolved dispute and penalties calculated | settlement event, audit |

#### 4.2.3 Shipment lifecycle

```mermaid
stateDiagram-v2
    [*] --> PLANNED
    PLANNED --> ASSIGNED: carrier assigned
    ASSIGNED --> PICKED_UP: pickup scan or event
    PICKED_UP --> IN_TRANSIT: departure confirmed
    IN_TRANSIT --> ARRIVED: arrival confirmed
    ARRIVED --> DELIVERED: POD accepted
    DELIVERED --> CLOSED: reconciliation complete
    IN_TRANSIT --> EXCEPTION: critical excursion or handling event
    EXCEPTION --> IN_TRANSIT: mitigation accepted and route resumes
    EXCEPTION --> RESOLVED: issue resolved
    RESOLVED --> CLOSED: reconciliation complete
    EXCEPTION --> CANCELLED: load diverted or cancelled
    CLOSED --> [*]
    CANCELLED --> [*]
```

#### 4.2.4 Excursion and alert lifecycle

```mermaid
stateDiagram-v2
    [*] --> DETECTED
    DETECTED --> ACTIVE: threshold exceeded for configured window
    ACTIVE --> CLOSED: temperature returns to range
    ACTIVE --> ACKNOWLEDGED: operator accepts
    ACKNOWLEDGED --> ESCALATED: SLA breached or severity increased
    ESCALATED --> RESOLVED: mitigation completed
    CLOSED --> RESOLVED: evidence linked and reviewed
    RESOLVED --> [*]
```

Alert deduplication key: `hash(tenant_id + shipment_id + excursion_id + alert_type + severity)`. Reopening the same excursion must update the existing alert or create a new escalation row, never duplicate the base alert.

#### 4.2.5 Refresh token lifecycle

```mermaid
stateDiagram-v2
    [*] --> ACTIVE
    ACTIVE --> ROTATED: presented once and exchanged
    ACTIVE --> REVOKED: logout or family revocation
    ACTIVE --> EXPIRED: TTL elapsed
    ROTATED --> REVOKED: replay detected
```

Only SHA-256 digests are stored. A replay of a rotated token revokes the entire family, implementing the behavior already present in `JwtTokenService` while making it durable in `refresh_tokens`.

#### 4.2.6 Amendment approval lifecycle

```mermaid
stateDiagram-v2
    [*] --> PROPOSED
    PROPOSED --> PARTIAL: one party approved
    PARTIAL --> APPROVED: all required parties approved
    PARTIAL --> REJECTED: any required party rejected
    PROPOSED --> REJECTED: proposer withdrew
    APPROVED --> APPLIED: new term version becomes active
    APPLIED --> [*]
    REJECTED --> [*]
```

### 4.3 Concurrency, idempotency, and ordering

| Problem | Mechanism |
| :--- | :--- |
| Concurrent contract acceptance | optimistic `version` plus `SELECT ... FOR UPDATE` on contract and required party rows |
| Concurrent batch reservation | `SELECT ... FOR UPDATE` on `product_batches`; check `available_kg`; create reservation atomically |
| Concurrent audit append | `audit_chains` row lock plus `sequence_no`; retry on conflict |
| Duplicate telemetry | Redis `SETNX` fast path plus DB unique `(tenant_id, recorded_at, deduplication_key)` |
| Duplicate POD | UNIQUE `(tenant_id, shipment_id, idempotency_key)` |
| Duplicate alert | UNIQUE `(tenant_id, deduplication_key)` |
| Outbox redelivery | consumer idempotency key stored in `processed_events`; ack only after side effect succeeds |
| Out-of-order telemetry | `recorded_at` drives domain evaluation; `received_at` tracks lateness; workers buffer by time window where needed |
| Stale read models | projection version stored with read model; rebuild from outbox/snapshot when behind |
| Double settlement | UNIQUE compliance result per contract/shipment and settlement state guard |

### 4.4 Cross-aggregate workflows and sagas

| Saga / process manager | Steps | Compensation |
| :--- | :--- | :--- |
| `DispatchShipmentSaga` | verify contract ACTIVE -> reserve batch -> create shipment PLANNED -> assign carrier -> dispatch -> emit `ShipmentDispatched` | release reservation and cancel shipment if carrier assignment or dispatch fails |
| `ExcursionResponseSaga` | detect excursion -> raise alert -> rescore risk -> recommend mitigation -> notify operator | suppress alert and close excursion if reading is corrected or threshold config was wrong |
| `DeliverySaga` | accept POD -> evaluate compliance -> update shipment DELIVERED -> update contract DELIVERED -> open dispute if failed checks | mark POD as disputed; keep prior state; never auto-settle |
| `SettlementSaga` | collect compliance -> calculate penalties -> require no open dispute -> settle contract | reverse penalty calculation snapshot and reopen dispute on downstream failure |

### 4.5 Event and audit contracts

Every domain event and outbox payload carries:

- `event_id`, `event_type`, `event_version`
- `tenant_id`
- `aggregate_type`, `aggregate_id`
- `correlation_id`
- `actor_user_id` or `actor_system`
- `occurred_at`
- redacted payload primitives only

Audit `AuditAction` vocabulary must expand beyond Phase 1 security actions to include contract, shipment, telemetry, risk, and compliance actions, for example `CONTRACT_ACCEPTED`, `CONTRACT_AMENDED`, `SHIPMENT_DISPATCHED`, `POD_RECORDED`, `EXCURSION_DETECTED`, `ALERT_ESCALATED`, `RISK_SCORED`, and `MITIGATION_APPROVED`.

---

## 5. Application management

### 5.1 Use-case catalogue

| Context | Use case | Input | Transaction / output | Emits |
| :--- | :--- | :--- | :--- | :--- |
| Identity | `RegisterUserUseCase` already implemented | registration command | tenant + user + audit in one tx | `UserRegistered` |
| Identity | `AuthenticateUserUseCase` already implemented | credentials | token pair + profile; audit | `UserLoggedIn` |
| Identity | `SendOTPUseCase` / `VerifyOTPUseCase` already implemented | challenge and code | challenge digest + verification state | OTP audit events |
| Registry | `CreateBusinessProfileUseCase` | tenant, owner user, legal details | profile row + audit | `ProfileCreated` |
| Registry | `VerifyProfileUseCase` | reviewer decision | profile status + reliability snapshot | `ProfileVerified` |
| Catalog | `CreateBatchUseCase` | product, lot, quantity, geo | batch row + audit | `BatchCreated` |
| Catalog | `ReserveInventoryUseCase` | batch, contract, quantity | reservation + batch decrement | `BatchReserved` |
| Matching | `MatchDemandUseCase` | demand ID, radius, policy | ranked candidates with explanations | `MatchComputed` read-model event |
| Contracts | `CreateContractUseCase` | parties, terms | contract v1 + audit | `ContractCreated` |
| Contracts | `AcceptContractUseCase` | contract, party, version | party signature, possibly ACTIVE state | `ContractAccepted` |
| Contracts | `AmendContractUseCase` | proposed terms, reason | amendment + approvals | `AmendmentProposed` |
| Shipments | `DispatchShipmentUseCase` | contract, batch, carrier | reservation + shipment + timeline | `ShipmentDispatched` |
| Shipments | `RecordPODUseCase` | shipment, quantity, grade, evidence key | POD + shipment + compliance input | `PODRecorded` |
| Telemetry | `IngestTelemetryBatchUseCase` | batch payload | dedupe result + enqueue | `TelemetryIngested` |
| Telemetry | `ProcessExcursionUseCase` | accepted readings | excursion + alert + outbox | `ExcursionDetected`, `AlertRaised` |
| Risk | `ScoreShipmentRiskUseCase` | shipment features | immutable assessment + mitigations | `RiskScored` |
| Compliance | `GenerateFSSAIReportUseCase` | tenant, period | report snapshot + object key | `ReportGenerated` |
| Notifications | `DeliverNotificationUseCase` | outbox event | channel attempt + retry state | `NotificationDelivered` |

### 5.2 Port strategy — extend, do not centralize

Keep the existing port files and add context-specific protocols. Do not create a single `IRepository` with dozens of methods.

| Context | Proposed ports |
| :--- | :--- |
| Registry | `IBusinessProfileReader`, `IBusinessProfileWriter`, `IReliabilitySnapshotPort` |
| Catalog | `IProductRepository`, `IBatchReader`, `IBatchWriter`, `IInventoryReservationPort`, `IDemandRepository` |
| Matching | `ICounterpartySearchPort`, `IGeocodePort`, `IMatchingPolicy` |
| Contracts | `IContractRepository`, `IContractTermsVersionStore`, `IContractTransitionStore`, `IAmendmentRepository` |
| Shipments | `IShipmentRepository`, `IShipmentEventStore`, `IPODRepository`, `IDeviceRegistry` |
| Telemetry | existing `ITelemetryIngestionPort`, `ITelemetryQueryPort`; add `IExcursionRepository`, `IAlertRepository`, `IIdempotencyStore`, `IEventPublisher` |
| Risk | existing `ISpoilageRiskModel`; add `IRiskAssessmentRepository`, `IMitigationRepository`, `IModelRegistry` |
| Notifications | existing `IObjectStore`; add `INotificationChannel`, `IOutboxPublisher`, `INotificationRepository` |
| Observability | `IMetricsRecorder`, `ITraceContext`, `IHealthProbe` |

Each port remains role-specific (ISP). In-memory implementations must satisfy the same behavioral contracts as SQL/Redis implementations (LSP).

### 5.3 Composition root evolution

The current `AppServices` and `build_in_memory_services()` are the right pattern. To avoid a god object, evolve toward grouped service bundles:

```
ProductServices
  identity: IdentityServices
  registry: RegistryServices
  catalog: CatalogServices
  matching: MatchingServices
  contracts: ContractServices
  shipments: ShipmentServices
  telemetry: TelemetryServices
  risk: RiskServices
  notifications: NotificationServices
  observability: ObservabilityServices
```

API dependencies then request a narrow `UseCaseBundle`, for example `ContractUseCases` or `TelemetryUseCases`, rather than the full registry. Rules:

1. Only `infrastructure/bootstrap.py` and test factories construct concrete adapters.
2. Routers never call repositories or SQLAlchemy sessions directly.
3. Workers use the same composition root as HTTP, with a job-scoped unit of work.
4. Feature flags and policies are injected as immutable values, as `IdentityPolicy` already does.
5. Production validates all credentials at startup; development uses ephemeral or mock adapters.

### 5.4 Transaction and unit-of-work rules

| Workflow | Boundary |
| :--- | :--- |
| Command use case | one aggregate mutation, audit row, and outbox row commit together |
| Query use case | read-only; no write transaction; may hit read model |
| Ingestion HTTP request | validate, dedupe in Redis, enqueue, return quickly; do not write telemetry in request path |
| Ingestion worker | insert telemetry, evaluate excursion, upsert alert, write outbox, commit once |
| Projection worker | update read model with version; idempotent by `event_id` |
| Notification worker | delivery attempt is its own transaction; retries tracked with backoff and DLQ |
| Audit append | inside the initiating transaction, with per-tenant chain lock |

### 5.5 Security and authorization management

- Keep short-lived JWT access tokens of at most 15 minutes; current validator enforces this.
- Use durable refresh token families with rotation, replay detection, and family revocation.
- Derive permissions from `role_permissions`; role strings alone should not be scattered across routers.
- Check authorization in two places: coarse RBAC at API dependency level and fine-grained ABAC in application policies, especially for cross-tenant contract parties.
- A resource outside the caller's tenant must return 404 or 403 without revealing existence; AT-001 already verifies this pattern.
- All privileged operations, including tenant suspension and role grants, append audit events.
- Object-storage presigned URLs are short-lived, tenant-prefixed, and scoped to one entity and filename.
- PII is encrypted at rest and redacted from logs, traces, errors, and analytics read models unless explicitly approved.

### 5.6 Observability and operations

- Propagate `X-Correlation-ID` from HTTP to audit, outbox, queue jobs, and logs.
- Structured log fields: `timestamp`, `level`, `correlation_id`, `tenant_id`, `user_id`, `route`, `latency_ms`, `job_id`, `error_code`.
- RED metrics: `http_requests_total`, `http_request_duration_seconds`, plus domain metrics such as `telemetry_events_ingested_total`, `excursions_detected_total`, `alerts_created_total`, `risk_scores_total`, and `outbox_publish_lag_seconds`.
- `/healthz` stays shallow; `/readyz` checks PostgreSQL, Redis, queue, and object storage with bounded timeouts and a short cache.
- Track projection lag and outbox depth as first-class SLOs.
- Add data-quality metrics: duplicate telemetry ratio, schema rejection count, orphaned event count, and audit chain verification failures.

### 5.7 Configuration and feature management

- Continue using `pydantic-settings`; production must require explicit secrets and force debug off.
- Add tenant settings for feature flags, threshold overrides, notification preferences, and retention policy.
- Keep commodity and matching weights versioned configuration, not hard-coded router constants.
- Treat policy changes as audited commands with an effective timestamp so old behavior remains explainable.
- Add migration-safe defaults for every new non-null column.

### 5.8 Testing strategy

| Test level | Focus |
| :--- | :--- |
| Domain unit | state machine edges, invariants, Haversine precision, Q10 decay, mitigation mapping |
| Application unit | use-case orchestration with fake ports; no DB or network |
| Contract tests | every adapter satisfies its protocol behavior, including LSP substitutions |
| Repository integration | tenant scoping, RLS policies, unique constraints, optimistic locking, JSONB round-trip |
| Migration tests | upgrade and downgrade against a clean PostgreSQL container; no destructive data loss |
| Idempotency tests | duplicate telemetry, POD, outbox delivery, and refresh replay |
| Audit tests | hash tampering, chain fork prevention, sequence continuity |
| Acceptance | AT-001 tenant isolation, AT-002 contracts, AT-003 matching, AT-004 telemetry, AT-005 load, and remaining AT-006 to AT-015 as defined in the verification plan |
| Load | 200 events/sec ingestion, 500 concurrent reads, P99 latency and connection-pool saturation checks |

---

## 6. Migration roadmap

### Phase 0 — Data foundation, before new product modules

**Goal:** make the existing Phase 1 schema safe to extend.

- Introduce Alembic and generate a baseline migration for current tables.
- Seed a governed system tenant for system-originated audit events.
- Add `tenants.slug` and `users.email_normalized`, `phone_e164`, `version`.
- Migrate global email uniqueness to tenant-qualified uniqueness using expand/contract: add new columns and constraints, dual-write, backfill, then drop old constraint after verification.
- Add FKs from tenant-scoped tables to `tenants`.
- Add RLS policies and transaction-local `app.tenant_id` handling.
- Add `audit_chains`, `sequence_no`, per-tenant unique hash, and locking append protocol.
- Expand `AuditAction`.
- Add `/readyz` dependency checks and outbox table skeleton.

**Definition of done:** migrations pass on a clean database; AT-001 passes against PostgreSQL with RLS; audit tamper and concurrent-append tests pass; Phase 1 tests remain green.

### Phase 2 — Registry, catalog, and matching

- Create registry, catalog, reservation, profile vector, and explanation tables.
- Add context-specific ports and use cases.
- Add profile/batch/demand endpoints and matching endpoint.
- Populate read models from outbox events.
- Add AT-003 tests for distance math, score transparency, and verification filtering.

### Phase 3 — Contracts and network

- Create contract, party, term-version, transition, amendment, and approval tables.
- Port the existing domain state machine into persisted use cases.
- Add MinIO/S3 evidence metadata and presigned upload/download flows.
- Add AT-002 tests for all legal/illegal transitions, concurrency, cross-tenant denial, and amendment approvals.

### Phase 4 — Shipments, telemetry, excursions, and risk

- Create shipment, timeline, device, POD, exception, and dispute tables.
- Create partitioned telemetry tables and retention jobs.
- Implement ingestion API, worker, dedup, excursion detection, alerting, and risk scoring.
- Add AT-004 tests for idempotent ingestion, excursion alert dedup, and deterministic decay.

### Phase 5 — Performance hardening

- Add PgBouncer transaction pooling, read replicas, Redis cache-aside paths, and rate limiting.
- Add load tests for 200 events/sec and 500 concurrent reads.
- Tune indexes from measured query plans; add BRIN and rollup tables where justified.
- Add AT-005 verification and connection-pool exhaustion tests.

### Phase 6 — Compliance and production readiness

- Add FSSAI report generation, audit verification jobs, DPDP erasure workflow, and object-storage lifecycle rules.
- Complete observability stack: Prometheus, Grafana dashboards, alerts, and SLOs.
- Add production Compose profile or cloud manifests.
- Execute AT-006 through AT-015 and final sign-off.

### 6.1 Backward-compatible migration technique

Use expand-contract for every breaking change:

1. **Expand:** add nullable/new columns, tables, indexes, and dual-write logic.
2. **Backfill:** migrate existing rows in batches with progress metrics.
3. **Verify:** compare old and new reads; assert counts and checksums.
4. **Switch:** move reads and writes to the new structure behind a feature flag.
5. **Contract:** only after a full release cycle, drop obsolete constraints or columns.

### 6.2 Rollback posture

- Every migration has a tested downgrade or a documented forward-fix.
- No migration drops audit or telemetry data.
- New constraints are added as `NOT VALID` where appropriate, validated after backfill.
- Feature flags allow behavioral rollback without schema rollback.

---

## 7. Requirement traceability

| SRS requirement | Design response |
| :--- | :--- |
| FR-IDN-001 to FR-IDN-004 | tenant/user schema, tenant-qualified identity, role permissions, sessions, current auth use cases |
| FR-IDN-005 | API scope, repository scope, RLS, cache prefixes, object-storage prefixes, cross-tenant party checks |
| FR-IDN-006 | `audit_chains`, `audit_events`, hash chaining, transition logs |
| FR-BRG-001 to FR-BRG-003 | `business_profiles`, certifications, reliability snapshots |
| FR-CAT-001 to FR-CAT-003 | products, batches, demand requirements, reservations |
| FR-MAT-001 to FR-MAT-004 | candidate read models, pgvector capability vectors, score explanations, verification filter |
| FR-CON-001 to FR-CON-005 | contracts, parties, immutable term versions, state machine, amendments, compliance results |
| FR-SHP-001 to FR-SHP-004 | shipments, timeline, devices, POD with idempotency, exceptions |
| FR-TLM-001 to FR-TLM-005 | partitioned telemetry, dedup, excursions, alerts, retention and rollups |
| FR-RSK-001 to FR-RSK-005 | commodity profiles, model registry, immutable assessments, mitigation actions |
| FR-ANL-001 to FR-ANL-003 | dashboard read models, KPI projections, waste avoidance snapshots |
| FR-NTF-001 to FR-NTF-003 | outbox, notifications, delivery attempts, channel adapters |
| NFR performance | PgBouncer, indexes, partitions, Redis, read models, load tests |
| NFR security | Argon2id, short JWT, rotating hashed refresh tokens, RLS, redaction, encrypted evidence |
| NFR maintainability | bounded contexts, ports, composition root, migrations, ADRs, test pyramid |

---

## 8. Architecture decision records to confirm

These choices should be recorded as ADRs before implementation starts:

1. **ADR-001 — Login identity model:** tenant-qualified email by default; optional global identifier index only if product requires it.
2. **ADR-002 — Identifier strategy:** adopt UUIDv7 for new high-volume tables while retaining UUID compatibility.
3. **ADR-003 — Cross-tenant contracts:** `contract_parties` is the authorization source; `contracts.tenant_id` alone is not sufficient.
4. **ADR-004 — Audit serialization:** per-tenant `audit_chains` row lock and sequence number.
5. **ADR-005 — Telemetry store:** PostgreSQL range partitioning first; evaluate TimescaleDB only if retention/query benchmarks justify it.
6. **ADR-006 — Read model strategy:** CQRS projections for matching and dashboards; no cross-aggregate joins in command handlers.
7. **ADR-007 — Outbox:** transactional outbox with at-least-once delivery and idempotent consumers.
8. **ADR-008 — PII/erasure:** status-based deactivation, crypto-shredding, and legal-hold exceptions rather than hard deletes.

---

## 9. Conclusion

The current PeriChain code already has the right architectural instincts. The product-grade step is not to rewrite it, but to complete the data and workflow system around it.

The highest-value sequence is:

1. make tenancy and audit database-enforced;
2. add registry/catalog data so matching has real inputs;
3. persist contracts with immutable terms and cross-tenant parties;
4. add shipments and partitioned telemetry with outbox-backed excursion/risk processing;
5. harden performance and compliance.

If these designs are implemented in the phased order above, PeriChain will remain loosely coupled and SOLID-compliant while gaining the durability, scalability, auditability, and operational clarity expected of an actual product.
