# Architecture & Technical Design Document (ADD)
## PeriChain: Multi-Tenant Perishable Supply-Chain Control Tower

- **Document Version:** 1.0
- **Author:** Gurunada Rao
- **Reference Standard:** ISO/IEC/IEEE 29148 / IEEE 830
- **Associated SRS:** [docs/SRS.md](file:///c:/Users/gurun/Documents/PROJECTS/active/PERISYSTEM/docs/SRS.md)
- **Status:** Approved for Implementation

---

## 1. Architectural Style & Design Principles

PeriChain is designed following **Hexagonal (Ports and Adapters) / Clean Architecture** principles combined with **Domain-Driven Design (DDD)**. This isolates critical domain invariants (contracts, cold-chain excursion algorithms, spoilage models) from transient infrastructure concerns (FastAPI, PostgreSQL, Redis, MinIO).

```
+------------------------------------------------------------------------+
|                                API Layer                               |
|        FastAPI Routers, Pydantic DTOs, Correlation ID, Auth Dep        |
+-----------------------------------+------------------------------------+
                                    |
+-----------------------------------v------------------------------------+
|                           Application Layer                            |
|             Use Cases, Command/Query Handlers, Service Ports           |
+-----------------------------------+------------------------------------+
                                    |
+-----------------------------------v------------------------------------+
|                             Domain Layer                               |
|         Aggregates, Entities, Value Objects, State Machines            |
|                   (Zero External Dependencies)                         |
+-----------------------------------+------------------------------------+
                                    ^
+-----------------------------------|------------------------------------+
|                        Infrastructure Layer                            |
|    SQLAlchemy, Repositories, Celery/ARQ, Redis, MinIO S3, Scikit/XGB   |
+------------------------------------------------------------------------+
```

### 1.1 SOLID Principles Application

| Principle | PeriChain Implementation Pattern |
| :--- | :--- |
| **Single Responsibility (SRP)** | - `ContractRouter`: HTTP serialization & status codes only.<br>- `CreateContractUseCase`: Validation & lifecycle initialization only.<br>- `Contract`: Enforces state transitions & invariant constraints.<br>- `SQLAlchemyContractRepository`: Persistence & SQL query execution with tenant filtering. |
| **Open/Closed (OCP)** | Strategy interfaces for ML Risk scoring (`ISpoilageRiskModel`), allowing interchangeable plug-ins (Logistic Regression, XGBoost, Rule-based Fallback) without modifying the scoring pipeline. |
| **Liskov Substitution (LSP)** | `InMemoryShipmentRepository` in unit tests can seamlessly substitute `PostgresShipmentRepository` in production without altering domain behavior or violating invariants. |
| **Interface Segregation (ISP)** | Granular interfaces: separating `ITelemetryIngestionPort` (high-throughput batch insert) from `ITelemetryQueryPort` (time-series slice aggregation). |
| **Dependency Inversion (DIP)** | Use-cases depend exclusively on abstract Protocols defined in `application/ports/`. Concrete adapters in `infrastructure/` implement these protocols and are injected by FastAPI's DI container. |

---

## 2. Multi-Tenancy Architecture & Security

### 2.1 Tenant Isolation Strategy
PeriChain uses a **Shared-Database, Tenant-Discriminator Column** model with application-enforced and session-enforced scoping:
- Every tenant-owned table contains `tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT`.
- The `TenantContext` is extracted by middleware from the verified JWT `sub` and claims, stored in Python `contextvars.ContextVar`.
- All repository queries automatically append `WHERE tenant_id = :tenant_id`.
- Composite primary or unique keys on tenant-specific resources: `(tenant_id, entity_id)`.
- Cross-tenant requests intentionally return `404 Not Found` (or `403 Forbidden`) to eliminate account/resource enumeration.

### 2.2 Role-Based Access Control (RBAC)
Roles are strictly enforced via FastAPI dependencies:
- `PLATFORM_ADMIN`: Tenant management, global feature flags, system health.
- `FARMER`: Listing batches, reviewing/accepting purchase contracts, tracking own dispatches.
- `MANUFACTURER`: Sourcing raw batches, managing processing contracts, dispatching finished goods.
- `DISTRIBUTOR`: Transport coordination, capacity management, warehouse handling.
- `RETAILER`: Demand publishing, contract creation, proof-of-delivery (POD) & inspection recording.
- `LOGISTICS_PROVIDER`: Telemetry transmission, status updates (picked up, arrived, delivered).
- `AUDITOR`: Read-only access to tamper-evident audit logs and historical timelines.

---

## 3. Core Subsystem Designs

### 3.1 Contract Lifecycle State Machine (`FR-CON-003`)

The contract lifecycle strictly enforces permissible transitions:

```mermaid
stateDiagram-v2
    [*] --> DRAFT
    DRAFT --> NEGOTIATING: Submit Counteroffer / Revision
    NEGOTIATING --> NEGOTIATING: Mutual Revisions
    NEGOTIATING --> ACTIVE: Mutual Acceptance
    DRAFT --> ACTIVE: Direct Acceptance
    DRAFT --> CANCELLED: Cancel Draft
    NEGOTIATING --> CANCELLED: Reject Terms
    ACTIVE --> IN_TRANSIT: Shipment Dispatched
    IN_TRANSIT --> DELIVERED: POD Confirmed
    DELIVERED --> SETTLED: Settlement / Payment Cleared
    DELIVERED --> DISPUTED: Quality / Excursion Dispute Raised
    DISPUTED --> RESOLVED: Dispute Settled / Amended
    RESOLVED --> SETTLED: Final Settlement
```

- Any attempt to execute an invalid transition (e.g. `DRAFT -> DELIVERED`) immediately halts with `InvalidStateTransitionException` mapping to `HTTP 409 Conflict`.
- Every transition logs an immutable record into `audit_events` capturing actor, correlation ID, previous state, new state, and payload delta.

### 3.2 Telemetry Ingestion & Excursion Pipeline (`FR-TLM-001` - `004`)

High-throughput telemetry ingestion is designed to sustain >= 200 events/sec:

```mermaid
sequenceDiagram
    autonumber
    actor IoT as IoT Sensor / Simulator
    participant API as Telemetry Ingestion API
    participant Redis as Redis (Idempotency Cache)
    participant Worker as Background Worker (ARQ)
    participant DB as PostgreSQL
    participant Risk as Spoilage Risk Engine

    IoT->>API: POST /api/v1/telemetry (batch or single)
    API->>Redis: Check Idempotency Key (event_id)
    alt Duplicate Event Key
        Redis-->>API: Key exists
        API-->>IoT: HTTP 200 OK (idempotent ignore)
    else New Event
        API->>Redis: SETNX event_id (TTL: 24h)
        API->>Worker: Enqueue Telemetry Processing Job
        API-->>IoT: HTTP 202 Accepted
    end

    Worker->>DB: Batch Insert into telemetry_events
    Worker->>Worker: Evaluate Excursion Window (Temp > Max for > 20 mins)
    opt Excursion Detected
        Worker->>DB: Record / Update Excursion Entity
        Worker->>DB: Create Deduplicated Alert
        Worker->>Risk: Trigger Spoilage Re-scoring
        Risk->>DB: Update RiskAssessment (Score, Shelf-life, Action)
    end
```

### 3.3 Spoilage-Risk Intelligence & Remaining Shelf-Life (`FR-RSK`)
- **Baseline Model:** Kinetic temperature-shelf life relationship based on the Arrhenius / $Q_{10}$ equation for perishable goods.
- **ML Scoring:** Gradient-boosted model (scikit-learn / LightGBM) trained on synthetic dataset (5,000+ shipments, 100,000+ readings) taking features:
  - `cumulative_degree_hours` (time spent above contractual threshold).
  - `transit_duration_hours`.
  - `commodity_baseline_shelf_life_days`.
  - `humidity_mean` & `humidity_std`.
  - `harvest_to_dispatch_lag_hours`.
- **Mitigation Recommendation Engine:** Deterministic rule engine evaluating risk scores:
  - Risk $\ge 0.85$ (Critical): Trigger expedited direct delivery or immediate diversion to nearest processor/discount buyer.
  - Risk $0.60 - 0.84$ (High): Flag for mandatory quality inspection at arrival, pre-notify receiver.
  - Risk $< 0.60$: Normal transit monitoring.

---

## 4. Production Hardening & Operational Readiness

### 4.1 Idempotency & Concurrency
- Telemetry events deduplicated via Redis `SETNX` on `hash(shipment_id, device_id, recorded_at)`.
- Contract and shipment mutations utilize database row locks (`SELECT FOR UPDATE`) or optimistic version checks to prevent race conditions during concurrent approval or dispatch.

### 4.2 Standard API Error Envelope
Every failure returns the unified contract:
```json
{
  "error": {
    "code": "STRING_ERROR_CODE",
    "message": "Human-readable description",
    "correlation_id": "c5ba8832-6e46-4e67-8aae-52e532de09e5",
    "timestamp": "2026-11-14T11:57:00Z",
    "details": []
  }
}
```

### 4.3 Observability
- **Structured JSON Logging:** Using `structlog` to emit JSON logs containing correlation ID, tenant ID, user ID, route, and duration.
- **Prometheus RED Metrics:** Exposed at `/metrics` (Request count, error count, latency histograms).
- **Health Checks:**
  - `/healthz`: Shallow liveness probe (returns 200 if process is up).
  - `/readyz`: Deep readiness probe (verifies PostgreSQL `SELECT 1`, Redis `PING`, and MinIO endpoint reachability; reports `503` with per-component status on failure).

