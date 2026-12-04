# PeriChain End-to-End Implementation Action Plan
## Mapped to MDPI Sustainability (2025) Research Paper & Clean Architecture Directives

- **Associated Research Paper:** [`docs/RESEARCH.pdf`](file:///c:/Users/gurun/Documents/PROJECTS/active/PERISYSTEM/docs/RESEARCH.pdf)
- **Research Synthesis & SSOT:** [`docs/RESEARCH_SYNTHESIS.md`](file:///c:/Users/gurun/Documents/PROJECTS/active/PERISYSTEM/docs/RESEARCH_SYNTHESIS.md)
- **Technical Architecture Document:** [`docs/ARCHITECTURE.md`](file:///c:/Users/gurun/Documents/PROJECTS/active/PERISYSTEM/docs/ARCHITECTURE.md)
- **Requirements Specification:** [`docs/SRS.md`](file:///c:/Users/gurun/Documents/PROJECTS/active/PERISYSTEM/docs/SRS.md)
- **Standard:** ISO/IEC/IEEE 29148 / SOLID Clean Architecture

---

## 1. Traceability Matrix: Research Tenets to PeriChain Architecture

The implementation is structured into 6 sequential, test-driven phases that directly operationalize the findings and modules of the research paper:

```mermaid
flowchart LR
    P1["Phase 1: Module 1<br/>Identity & 2FA Auth<br/>(Sec 4.2, 4.3)"] --> P2["Phase 2: Decision Engine<br/>Geospatial Matcher<br/>(Eq 1-5, Sec 4.6)"]
    P2 --> P3["Phase 3: Module 2<br/>Contracts & Network<br/>(Sec 4.1, 4.4)"]
    P3 --> P4["Phase 4: Telemetry<br/>Cold-Chain & Decay<br/>(Sec 3.0, 4.1)"]
    P4 --> P5["Phase 5: High Perf<br/>PgBouncer & Redis<br/>(Sec 5.1, Tab 6-7)"]
    P5 --> P6["Phase 6: Compliance<br/>FSSAI & Verification<br/>(Sec 5.2, AT 1-15)"]
```

---

## 2. Phase-by-Phase Action Plan

### Phase 1: Identity, Verification & Tenant Context (Research Module 1)
> **Goal:** Eliminate supply chain fraud and establish verified profiles for Farmers, Manufacturers, Distributors, Wholesalers, and Retailers with sub-5ms authenticated requests.
> **Research Anchor:** Section 4.2 (Authentication) & Section 5.1 (Auth query latency mitigation).

- [ ] **1.1 Pure Domain Entities (`src/perichain/domain/identity/`):**
  - Define `User`, `Tenant`, `Role` (Farmer, Manufacturer, Distributor, Wholesaler, Retailer), and `UserVerificationStatus` (`PENDING`, `PHONE_VERIFIED`, `KYC_VERIFIED`, `REJECTED`).
  - Domain exceptions: `InvalidCredentialsException`, `UnverifiedAccountException`, `TenantAccessViolationException`.
- [ ] **1.2 Application Ports & Use Cases (`src/perichain/application/identity/`):**
  - Protocols: `IUserRepository`, `ITenantRepository`, `IOTPVerificationService` (abstracting Twilio Phone Activity API), `ITokenService`, `ICacheService`.
  - Use Cases:
    - `RegisterUserUseCase`: Tenant registration and user onboarding.
    - `SendPhoneOTPUseCase` & `VerifyPhoneOTPUseCase`: 2FA phone-based verification.
    - `AuthenticateUserUseCase`: Credential verification generating access/refresh JWT tokens.
- [ ] **1.3 Infrastructure Adapters (`src/perichain/infrastructure/`):**
  - `Argon2idPasswordHasher`: Cryptographic password hashing (>= 12 cost factor).
  - `MockTwilioOTPService` (dev/test) & `TwilioOTPService` (prod).
  - `RedisSessionCache`: Caching validated JWT tokens and user tenant context (TTL 15m) to resolve the 429ms auth latency identified in the research paper.
  - SQLAlchemy models & repositories for users and tenants with mandatory `tenant_id` scoping.
- [ ] **1.4 API Layer & Middlewares (`src/perichain/api/`):**
  - `TenantContextMiddleware`: Validates `tenant_id` from token claims, guarantees zero cross-tenant contamination.
  - Dependency: `get_current_active_user` and `get_current_tenant`.
  - Endpoints (`/api/v1/auth/`):
    - `POST /register`: Register user & tenant organization.
    - `POST /otp/send` & `POST /otp/verify`: Phone 2FA verification.
    - `POST /login`: Issue JWT token pair.
    - `GET /me`: Return verified profile and roles.
- [ ] **1.5 Verification Suite:**
  - Unit tests: User entity invariants, password hashing, OTP expiration.
  - Acceptance Test: `AT-001` (Tenant Isolation & RBAC).

---

### Phase 2: Decision Engine & Geospatial Recommendation (Research Equations 1–5)
> **Goal:** Connect farmers directly with nearby buyers, bypassing parasitic intermediaries and minimizing transit perishability.
> **Research Anchor:** Section 4.6 (GeoServices) & Equations 1–5 (Haversine, $S_{\text{geo}}$, $S_{\text{nat}}$, $S_{\text{int}}$, $S_{\text{total}}$).

- [ ] **2.1 Domain Mathematics (`src/perichain/domain/catalog/matching.py`):**
  - Implement Haversine Distance ($d = 2 R \arcsin(\theta)$) in pure Python.
  - Compute Proximity Score ($S_{\text{geo}} = \frac{1}{d + 1}$).
  - Compute Jurisdiction/National Priority ($S_{\text{nat}} \in \{0, 1\}$).
  - Compute Product & Domain Similarity ($S_{\text{int}} = \text{CosineSimilarity}(\vec{I}_{\text{req}}, \vec{I}_{\text{supply}})$).
  - Composite Decision Algorithm:
    $$S_{\text{total}} = w_{\text{geo}} S_{\text{geo}} + w_{\text{nat}} S_{\text{nat}} + w_{\text{int}} S_{\text{int}}$$
  - Parameterized commodity profiles (e.g. strawberries/berries: $w_{\text{geo}}=0.60$, grain/pulses: $w_{\text{geo}}=0.30$).
- [ ] **2.2 Application Matching Orchestration (`src/perichain/application/matching/`):**
  - `MatchDemandUseCase`: Query supply batches within radius, apply scoring algorithm, rank counterparties, filter by verification status (`KYC_VERIFIED`).
- [ ] **2.3 Infrastructure & Geolocation Adapter (`src/perichain/infrastructure/geo/`):**
  - `GeopyAddressResolver`: Reverse geocoding and coordinate caching.
  - Spatial indexing in PostgreSQL (`PostGIS` or indexed lat/long bounding-box queries).
- [ ] **2.4 API Layer (`src/perichain/api/v1/catalog/`):**
  - `POST /api/v1/catalog/match-demand`: Given demand specs and coordinates, returns ranked potential partners with transparent distance and affinity breakdowns.
- [ ] **2.5 Verification Suite:**
  - Unit tests: Precision of Haversine formula against verified geographical coordinates (e.g., Bhimavaram to Hyderabad).
  - Mathematical boundary tests: $d = 0 \implies S_{\text{geo}} = 1.0$; orthogonality tests for $S_{\text{int}}$.
  - Acceptance Test: `AT-003` (Geospatial & Commodity Matching).

---

### Phase 3: Contract Lifecycle & Business Social Network (Research Module 2)
> **Goal:** Replace informal verbal agreements with enforceable, immutable digital contracts and portfolio transparency.
> **Research Anchor:** Section 4.1 (Contract creation), Section 4.3 (Module 2 Social Network), Section 4.4 (Supabase storage model).

- [ ] **3.1 Domain Aggregate & State Machine (`src/perichain/domain/contracts/`):**
  - Formalize lifecycle states: `DRAFT` $\to$ `OFFERED` $\to$ `ACCEPTED` $\to$ `IN_TRANSIT` $\to$ `FULFILLED` / `BREACHED` / `CANCELLED`.
  - Enforce contract invariants: price $> 0$, quantity $> 0$, SLA temperature bounds, expiration window.
  - State machine transitions with immutable `AuditEvent` generation. Illegal transitions reject with `InvalidContractStateException` ($\to$ `409 Conflict`).
- [ ] **3.2 Application Contract Use Cases (`src/perichain/application/contracts/`):**
  - `CreateContractUseCase`: Manufacturer or Trader drafts contract with SLA terms.
  - `AcceptContractUseCase`: Counterparty signs contract; locks inventory/batch.
  - `AmendContractUseCase`: Bilateral amendment with version incrementing.
  - `CreatePostUseCase` & `ListFeedUseCase`: Network portfolio sharing with image/document attachments.
- [ ] **3.3 Infrastructure Persistence & Storage (`src/perichain/infrastructure/`):**
  - SQLAlchemy `ContractModel`, `ContractTermModel`, `PostModel`.
  - Object storage adapter (`MinIOS3StorageAdapter`): Generates presigned URLs for media upload namespaced as `/{tenant_id}/contracts/{contract_id}/{filename}`.
  - Database row-level locking (`with_for_update`) during contract acceptance to prevent race conditions.
- [ ] **3.4 API Layer (`src/perichain/api/v1/`):**
  - `POST /api/v1/contracts`: Draft contract.
  - `POST /api/v1/contracts/{id}/offer` & `POST /api/v1/contracts/{id}/accept`.
  - `GET /api/v1/contracts`: Filtered list with pagination and tenant isolation.
  - `POST /api/v1/network/posts`: Publish portfolio update with presigned upload URL.
- [ ] **3.5 Verification Suite:**
  - State machine transition tests (verifying all valid and invalid edges).
  - Multi-tenant isolation test: Tenant A cannot view or sign Tenant B's contract.
  - Acceptance Test: `AT-002` (Contract State Transitions & Concurrency).

---

### Phase 4: Cold-Chain Telemetry, Kinetic Shelf-Life & Alerts (Research Section 3)
> **Goal:** Prevent avoidable spoilage by ingesting environmental IoT data at 200+ ev/s and triggering automated mitigations before spoilage occurs.
> **Research Anchor:** Section 2 & 3 (IoT traceability, cold chains, real-time quality monitoring).

- [ ] **4.1 Domain Telemetry & Shelf-Life Kinetics (`src/perichain/domain/`):**
  - `TelemetryEvent`: Ingests temperature (°C), relative humidity (%), shock/vibration (g), GPS coordinates, recorded timestamp.
  - `ExcursionRuleEngine`: Evaluates readings against commodity threshold profiles (e.g., fresh milk: $2^\circ\text{C} - 4^\circ\text{C}$; ambient excursion $> 8^\circ\text{C}$).
  - `ArrheniusDecayModel`: Kinetic shelf-life reduction based on temperature integral over time ($Q_{10}$ temperature quotient).
  - `MitigationEngine`: Triggers recommended mitigations (`REROUTE_COLD_STORAGE`, `ACCELERATE_DISPATCH`, `DISCOUNT_SALE`, `DISPOSAL`).
- [ ] **4.2 High-Throughput Application Ingestion (`src/perichain/application/telemetry/`):**
  - `IngestTelemetryBatchUseCase`: Validates batch of telemetry records.
  - Deterministic idempotency check via Redis bloom filter / deduplication key: `hash(shipment_id + recorded_at + event_id)`.
  - Dispatches excursion events to background worker for shelf-life decay calculation.
- [ ] **4.3 Infrastructure Ingestion & Asynchronous Worker:**
  - TimescaleDB / partitioned PostgreSQL table for high-volume timeseries events.
  - Async worker (ARQ / Celery) processing excursion evaluations without blocking the HTTP ingestion pipeline.
- [ ] **4.4 API Layer (`src/perichain/api/v1/telemetry/`):**
  - `POST /api/v1/telemetry/ingest`: Accepts batch payloads (up to 1,000 events/request), responding $< 20\text{ ms}$ with standard envelope.
  - `GET /api/v1/shipments/{id}/telemetry`: Retrieve timeseries history with excursion markers.
- [ ] **4.5 Verification Suite:**
  - Idempotency test: Re-submitting identical telemetry batches yields HTTP 200 without duplicate records.
  - Shelf-life decay regression test: Proves temperature excursions accelerate expiry date deterministically.
  - Acceptance Test: `AT-004` (Idempotent Ingestion & Excursion Alerts).

---

### Phase 5: High-Performance Infrastructure & Connection Optimization (Research Section 5.1)
> **Goal:** Satisfy empirical performance standards from paper Tables 6 & 7 (sub-5ms query pooling, high read-to-write optimization).
> **Research Anchor:** Section 5.1 (Supabase Query Performance, PgBouncer pooling, read-heavy workloads).

- [ ] **5.1 Connection Pooling & Database Optimization:**
  - Configure SQLAlchemy Async Engine with PgBouncer transaction pooling mode.
  - Implement composite indexes on `(tenant_id, status)`, `(tenant_id, created_at)`, and `(shipment_id, recorded_at)`.
- [ ] **5.2 Multi-Tier Caching Architecture:**
  - Redis cache-aside implementation for read-heavy resources:
    - User/Tenant permissions (TTL 15m).
    - Stakeholder discovery catalog (TTL 5m, invalidated on new batch creation).
    - Contract SLA terms (immutable once accepted).
- [x] **5.3 Rate Limiting & Resource Protection:**
  - Sliding-window Redis rate limiter middleware (`X-RateLimit-*` headers, `Retry-After`, `RATE_LIMIT_EXCEEDED` envelope) with per-account OTP/login policy controls.
- [ ] **5.4 Performance & Load Testing:**
  - Locust load-test script simulating 200 events/sec continuous telemetry ingestion and 500 concurrent read requests.
  - Target: $P_{99}$ latency $< 50\text{ ms}$, zero database connection exhaustion.
  - Acceptance Test: `AT-005` (High-Throughput Load Verification).

---

### Phase 6: Regulatory Compliance (FSSAI), Observability & Production Verification
> **Goal:** Ensure legal admissibility under Indian food safety regulations (FSSAI) and complete system auditability.
> **Research Anchor:** Section 5.2 (Regulatory Challenges, FSSAI, CDSCO, DPDP Act 2023) & Section 6 (Conclusions).

- [ ] **6.1 Regulatory Compliance & Audit Reports (`src/perichain/application/reports/`):**
  - `GenerateFSSAIComplianceReportUseCase`: Generates tamper-evident PDF/JSON cold-chain excursion certificates for dispute resolution.
  - Cryptographic hash chaining on `AuditEvent` records ensuring ledger-grade non-repudiation.
- [ ] **6.2 Production Observability & RED Metrics (HTTP portion complete):**
  - Structured logging with `structlog` formatting JSON logs with `correlation_id`, `tenant_id`, and `latency_ms` (done); deep `/readyz` probes for DB/Redis/MinIO (done).
  - Prometheus RED metrics at `/metrics` (HTTP counters/histogram done):
    - `http_requests_total{status, route}`
    - `http_request_duration_seconds{route}`
    - `telemetry_events_ingested_total`
    - `excursions_detected_total{commodity}`
- [ ] **6.3 Comprehensive Acceptance Test Suite:**
  - Automated test runner verifying ISO 29148 acceptance test cases:
    - `AT-001` through `AT-015`.
- [ ] **6.4 Pilot Deployment Readiness:**
  - Docker Compose production profile: FastAPI app, PostgreSQL (timeseries ready), PgBouncer, Redis, MinIO, Prometheus, Grafana.

---

## 3. Implementation Schedule & Deliverables Roadmap

```
Sprint 1: Phases 1 & 2 (Identity & Decision Engine)
├── User/Tenant Domain + Argon2id + 2FA OTP Service
├── Haversine & Cosine Similarity Matcher (Eq 1-5)
└── Unit tests + AT-001, AT-003

Sprint 2: Phases 3 & 4 (Contracts & Cold-Chain Telemetry)
├── Contract State Machine + Audit Trail + MinIO Presigned URLs
├── 200 ev/s Telemetry Ingest + Arrhenius Shelf-Life Decay
└── Unit tests + AT-002, AT-004

Sprint 3: Phases 5 & 6 (Performance Optimization & Compliance)
├── PgBouncer Pooling + Redis Caching + Rate Limiter
├── FSSAI Compliance Reporting + Prometheus Metrics
└── Load testing (Locust) + AT-005 to AT-015 Final Sign-Off
```

---
*Status: Ready for Phase 1 execution.*
