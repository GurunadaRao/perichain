---
trigger: always_on
description: Production-ready clean architecture and SOLID design rules for PeriChain
---

# PeriChain Production Architecture & SOLID Rules

## 1. Domain-Driven & Hexagonal Architecture Layers
- **Domain Layer (`src/perichain/domain/`):**
  - Pure Python (standard library + dataclasses/Pydantic domain models).
  - Absolutely NO imports from `fastapi`, `sqlalchemy`, `redis`, or any network/framework packages.
  - Houses Domain Entities, Value Objects, Domain Events, Domain Exceptions, and Invariant Validators.
  - Encapsulates state machines (e.g., `ContractLifecycleStateMachine`, `ShipmentLifecycleStateMachine`).

- **Application Layer (`src/perichain/application/`):**
  - Contains Use Cases / Command & Query Handlers.
  - Defines Ports: abstract interfaces (`typing.Protocol`) for repositories, external services, email, cache, ML scorers, and object storage.
  - Coordinates transactions and dispatches domain events to the outbox/worker.

- **Infrastructure Layer (`src/perichain/infrastructure/`):**
  - Implements the Ports defined in `application/ports/`.
  - SQLAlchemy ORM models and mapping to/from domain entities.
  - Database repositories enforcing `WHERE tenant_id = :tenant_id` on all queries.
  - Redis adapters for caching, locks, and sliding-window rate limiting.
  - Celery / ARQ worker tasks for async processing (telemetry batch excursion checks, alerts).
  - MinIO / S3 client for presigned URLs and evidence storage.
  - ML model loaders and scoring runtime (`scikit-learn`, `xgboost`).

- **Presentation / API Layer (`src/perichain/api/`):**
  - FastAPI routers organized by feature (`v1/auth`, `v1/contracts`, `v1/shipments`, `v1/telemetry`, `v1/dashboards`).
  - Request/Response DTO schemas using Pydantic v2.
  - Dependency Injection for database sessions, authenticated current user, and tenant context.
  - Middlewares: Correlation ID (`X-Correlation-ID`), Request Latency Logging, Global Exception to Standard JSON Envelope.

## 2. SOLID Rules in Daily Implementation
1. **Single Responsibility:** A class or module must do one thing. If an API router handler exceeds ~25 lines, extract business logic into a dedicated Use Case.
2. **Open/Closed:** Implement behaviors that vary by policy or configuration via Strategy Protocols (e.g., `ISpoilageRiskModel`, `IExcursionDetector`, `INotificationSender`).
3. **Liskov Substitution:** All repository implementations (including mock/in-memory test repositories) must behave identically with respect to contracts, exceptions, and tenant filtering.
4. **Interface Segregation:** Keep protocols minimal. Prefer `IContractReader` and `IContractWriter` over a single monolithic `IContractManager` when callers only need one capability.
5. **Dependency Inversion:** Use Cases receive their dependencies as abstract protocols in `__init__`. FastAPI injects concrete implementations via `Depends()`.

## 3. Strict Multi-Tenancy Invariant
- **Rule:** Under no circumstance shall any SQL query or database operation return or modify data belonging to another tenant.
- All repository methods must accept an explicit `tenant_id: UUID` (derived from the verified JWT / API key), or operate inside a tenant-scoped session context.
- Unit and integration tests must explicitly test cross-tenant isolation (Attempting to fetch Tenant A's shipment using Tenant B's credentials must return HTTP 404/403).

## 4. Idempotency & Concurrency Control
- Telemetry ingestion endpoints must support at-least-once delivery with deduplication using Redis or DB unique constraints on `(shipment_id, recorded_at, event_id)`.
- Concurrent contract transitions must utilize database row locking (`SELECT FOR UPDATE`) or optimistic concurrency versioning (`version_id`) to prevent race conditions.

## 5. Standard Error Handling
- Never leak raw stack traces, database schema details, or unhandled exceptions to HTTP clients.
- Every exception must map to an appropriate HTTP status code (`400`, `401`, `403`, `404`, `409`, `422`, `500`) with the unified error payload:
  `{"error": {"code": str, "message": str, "correlation_id": str, "timestamp": str, "details": list}}`

