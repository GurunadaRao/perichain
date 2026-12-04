# AGENTS.md — PeriChain Engineering Rules & Architecture Directives

## 1. System Vision & Non-Negotiable Standards
PeriChain is an enterprise-grade, multi-tenant perishable supply-chain control tower prototype designed according to ISO/IEC/IEEE 29148 requirements.
Every line of code and architectural decision must satisfy two foundational pillars:
1. **Strict adherence to SOLID principles and Clean/Hexagonal Architecture.**
2. **Production-ready engineering:** Zero data leaks across tenants, deterministic state machines, idempotent operations, defensive type safety, and comprehensive observability.

---

## 2. SOLID Design Principles (Mandatory)

### S — Single Responsibility Principle (SRP)
- **Routers/Controllers (`api/`):** Sole responsibility is request validation, HTTP status mapping, and delegating to application use-cases. No business logic or raw SQL queries in routers.
- **Application Services / Use-Cases (`application/`):** Sole responsibility is orchestrating a single business workflow (e.g., `AcceptContractUseCase`, `IngestTelemetryBatchUseCase`).
- **Domain Entities / Aggregates (`domain/`):** Pure business logic, state machines, invariants, and calculations (e.g., shelf-life decay, excursion evaluation). Completely decoupled from frameworks, databases, or HTTP concepts.
- **Repositories (`infrastructure/persistence/`):** Sole responsibility is persistence and querying with mandatory tenant isolation.

### O — Open/Closed Principle (OCP)
- Core workflows must be open for extension, closed for modification.
- Use the Strategy pattern (via `typing.Protocol` or `abc.ABC`) for interchangeable components:
  - **Risk Intelligence:** Base interface `IRiskScoringModel` with implementations: `BaselineLogisticModel`, `XGBoostRiskModel`, `RuleBasedFallbackModel`.
  - **Storage:** `IObjectStore` with `MinIOStorage` (dev) and `S3Storage` (prod).
  - **Notifications:** `INotificationChannel` with `InAppNotifier`, `EmailNotifier`, `WebhookNotifier`.

### L — Liskov Substitution Principle (LSP)
- Derived implementations or test doubles (e.g., `InMemoryContractRepository` vs `SQLAlchemyContractRepository`) must satisfy all behavioral invariants of the interface without throwing unexpected exceptions or altering business guarantees.
- Subtypes must preserve data integrity and contract pre/post-conditions.

### I — Interface Segregation Principle (ISP)
- Do not create bloated "god" interfaces. Clients should not be forced to depend on methods they do not use.
- Prefer fine-grained protocols:
  - `IShipmentReader` (read-only queries) vs `IShipmentWriter` (status mutations).
  - `ITelemetryIngester` (batch ingestion) vs `ITelemetryQueryService` (timeseries reads).

### D — Dependency Inversion Principle (DIP)
- High-level business logic (`domain/` and `application/`) **MUST NEVER** import or depend directly on low-level infrastructure (`infrastructure/` or `api/`).
- Domain defines repository and external client interfaces (Ports). Infrastructure implements them (Adapters).
- All dependencies are injected via FastAPI dependencies (`Depends`) or constructor injection.

---

## 3. Clean Layered Architecture & Directory Structure

All code in PeriChain must strictly adhere to the following package structure:

```
src/perichain/
├── domain/                      # PURE DOMAIN LAYER (Zero external dependencies)
│   ├── common/                  # Base entities, Value Objects, Domain Exceptions
│   ├── identity/                # Tenant, User, Role, Permissions
│   ├── registry/                # Business profiles, Verifications, Reliability
│   ├── catalog/                 # Products, Batches, Demand Requirements
│   ├── contracts/               # Contract aggregate, State machine, Terms, Amendments
│   ├── shipments/               # Shipment aggregate, Timeline, POD
│   ├── telemetry/               # Telemetry events, Excursion detection rules
│   └── risk/                    # Shelf-life decay, Spoilage risk, Mitigations
│
├── application/                 # APPLICATION / USE-CASE LAYER
│   ├── common/                  # Pagination, Result/Either envelopes, Base interfaces
│   ├── contracts/               # CreateContractUseCase, TransitionContractUseCase
│   ├── telemetry/               # IngestTelemetryUseCase, ProcessExcursionsUseCase
│   ├── matching/                # MatchDemandUseCase (geospatial & scoring)
│   ├── risk/                    # ScoreShipmentRiskUseCase
│   └── ports/                   # Abstract Repository & Service Interfaces (Protocols)
│
├── infrastructure/              # INFRASTRUCTURE & ADAPTERS LAYER
│   ├── database/                # SQLAlchemy models, Engine, Session management
│   ├── persistence/             # Repository implementations (with Tenant scoping)
│   ├── cache/                   # Redis cache & rate limiter adapter
│   ├── queue/                   # Background worker (ARQ / Celery) tasks
│   ├── storage/                 # MinIO / S3 client adapter
│   ├── ml/                      # scikit-learn / XGBoost model runtimes & pipelines
│   └── observability/           # OpenTelemetry, Prometheus metrics, Structlog
│
└── api/                         # PRESENTATION / HTTP API LAYER
    ├── v1/                      # Versioned API routes
    │   ├── auth/                # Login, registration, token refresh, OTP
    │   ├── contracts/           # Contract endpoints
    │   ├── shipments/           # Shipment endpoints
    │   ├── telemetry/           # High-throughput ingestion endpoints
    │   └── dashboards/          # Operational analytics & metrics
    ├── middlewares/             # Tenant context, Correlation ID, Rate limiting
    ├── dependencies/            # Auth, RBAC, DB session, Tenant injection
    └── schemas/                 # Pydantic v2 request/response schemas
```

---

## 4. Production-Ready Engineering Directives

### 4.1 Strict Multi-Tenancy & Zero Data Leakage
- Every tenant-scoped entity **MUST** possess a `tenant_id` foreign key.
- **Mandatory Query Scoping:** Every database query executed on behalf of a tenant must filter by `tenant_id`. No raw unrestricted queries.
- Requests without a valid authenticated tenant context must be rejected immediately (`401 Unauthorized` / `403 Forbidden`).
- Attempting to access another tenant's resource by ID must return `404 Not Found` (or `403 Forbidden`) without leaking resource existence or metadata.
- Object storage keys must be namespaced: `/{tenant_id}/{entity_type}/{entity_id}/{filename}`.

### 4.2 State Machine Rigor
- Business entities with lifecycles (`Contract`, `Shipment`, `Alert`) must enforce explicit, deterministic state machines.
- Illegal state transitions (e.g., trying to deliver a `DRAFT` contract or close an unresolved `EXCEPTION` shipment) must raise a domain exception mapped to `HTTP 409 Conflict` with a machine-readable code (e.g., `INVALID_STATE_TRANSITION`).
- All state transitions must emit an immutable `AuditEvent`.

### 4.3 High-Throughput Ingestion & Idempotency
- Telemetry ingestion (`FR-TLM-001`, `FR-TLM-002`) must handle at least 200 events/sec sustained.
- **Idempotency:** Every telemetry event has a deterministic deduplication key (`event_id` or hash of `device_id + recorded_at`). Duplicate submissions must return success (`200 OK`) without double-persisting or re-triggering excursion alerts.

### 4.4 Defensive Error Handling & Standard Envelope
All API errors must return a standardized, predictable JSON schema:
```json
{
  "error": {
    "code": "ENTITY_NOT_FOUND",
    "message": "Human-readable description",
    "correlation_id": "c5ba8832-6e46-4e67-8aae-52e532de09e5",
    "timestamp": "2026-11-14T11:55:00Z",
    "details": [
      { "field": "temperature_c", "issue": "Value out of plausible sensor range" }
    ]
  }
}
```

### 4.5 Security & Secret Management
- Passwords must be hashed using Argon2id or bcrypt (cost factor >= 12).
- Access tokens: Short-lived (max 15 mins). Refresh tokens: Stored hashed, revocable, and rotated upon use.
- Zero secrets, raw passwords, unhashed tokens, or PII in logs or error payloads.
- All external credentials configured strictly via environment variables (`pydantic-settings`).

### 4.6 Observability by Default
- Every incoming HTTP request and async job must be assigned a unique `X-Correlation-ID`.
- Logs must be structured JSON (via `structlog`) containing: `timestamp`, `level`, `correlation_id`, `tenant_id`, `user_id`, `route`, `latency_ms`.
- Standard RED metrics (Rate, Errors, Duration) exposed at `/metrics` for Prometheus.
- Health endpoints: `/healthz` (liveness) and `/readyz` (readiness checking DB, Redis, and MinIO).

### 4.7 Testing & Verification Discipline
- **Unit Tests:** Pure domain logic, state machines, excursion detection, and shelf-life calculations must have >= 80% test coverage with zero external dependencies (no DB, no network).
- **Integration Tests:** Repository queries, tenant scoping, and state transitions verified against real or test-containerized PostgreSQL/Redis.
- **Acceptance Tests:** Verified against acceptance test matrix `AT-001` through `AT-015`.

