# Telemetry Ingestion System - Action Plan
## PeriChain Control Tower Prototype
**Date**: Friday, November 27, 2026
**Priority**: FR-TLM-001, FR-TLM-002 (Highest)
**Architecture**: Clean Architecture / Hexagonal Architecture (SOLID, ISO/IEC/IEEE 29148 compliant)

---

## 1. Overview

The Telemetry Ingestion System is the backbone of the PeriChain perishable supply-chain control tower. It must handle **≥200 events/sec sustained** with **strict idempotency** to prevent double-persisting or re-triggering excursion alerts for duplicate submissions.

This plan follows the **Production-Grade Clean Architecture** directives from AGENTS.md:
- **SOLID principles** strictly adhered to
- **Domain layer** contains pure business logic, state machines, and excursion detection rules
- **Application layer** orchestrates use cases with no framework dependencies
- **Infrastructure layer** provides adapters (database, cache, OTP, etc.)
- **API layer** handles request validation, HTTP status mapping, and delegation

---

## 2. System Requirements (from AGENTS.md §4.3)

| Requirement | Description |
|---|---|
| **FR-TLM-001** | Handle ≥200 events/sec sustained telemetry ingestion |
| **FR-TLM-002** | Idempotency: Every event has deterministic deduplication key (`event_id` or hash of `device_id + recorded_at`). Duplicates return `200 OK` without double-persisting or re-triggering alerts |
| **Domain** | Excursion detection rules per contract terms (temperature/humidity thresholds) |
| **Multi-tenancy** | Every entity must have `tenant_id`; all queries scoped by tenant |
| **Zero data leakage** | Accessing another tenant's resources returns 404/403 without leaking existence |
| **Audit events** | All state transitions emit immutable `AuditEvent` |

---

## 3. High-Level Architecture

```mermaid
graph TD
    %% API Layer
    subgraph API Layer
        direction LR
        TLM_Router[POST /telemetry]:::api
    end

    %% Application Layer
    subgraph Application Layer
        direction LR
        Ingest_TLM[IngestTelemetryUseCase]:::app
        Process_Excursions[ProcessExcursionsUseCase]:::app
    end

    %% Domain Layer
    subgraph Domain Layer
        direction LR
        TelemetryEvent[TelemetryEvent Entity]:::domain
        ExcursionRule[Excursion Detection Rules]:::domain
        UserStateMachine[User State Machine]:::domain
    end

    %% Infrastructure Layer
    subgraph Infrastructure Layer
        direction LR
        SQL_Repo[SQLAlchemy Repository]:::infra
        Redis_Cache[Redis Cache]:::infra
        MinIO_Store[MinIO / S3]:::infra
    end

    %% Connections
    TLM_Router --> Ingest_TLM
    Ingest_TLM --> TelemetryEvent
    TelemetryEvent --> ExcursionRule
    ExcursionRule --> Process_Excursions
    Ingest_TLM --> SQL_Repo
    Ingest_TLM --> Redis_Cache
```

---

## 4. Component Breakdown

### 4.1 Domain Layer (Pure Business Logic - Zero External Dependencies)

**Entity: `TelemetryEvent`**
- `event_id: UUID` (primary dedup key, hashed from `device_id + recorded_at`)
- `tenant_id: UUID` (mandatory foreign key, row-level security)
- `device_id: str`
- `recorded_at: datetime` (UTC)
- `temperature_c: float`
- `humidity_rh: float`
- `status: str` (e.g., "NORMAL", "WARNING", "EXCURSION")
- `batch_id: UUID | None` (optional batch grouping)
- `metadata: dict` (freeform, extensible)

**Value Objects:**
- `SensorReading` (validates temperature/humidity ranges)
- `DedupKey` (computed from `device_id + recorded_at`, ensures deterministic hashing)

**Domain Exceptions:**
- `InvalidSensorReading` - values out of plausible sensor range
- `DuplicateEventRejection` - idempotency violation (returns 200 OK, not 409)
- `TenantIsolationViolation` - accessing other tenant's events (404/403)

**Excursion Detection Rules** (domain-only, no DB/network):
- Validate `temperature_c` against contract-specific thresholds
- Validate `humidity_rh` against contract-specific thresholds
- Emit `ExcursionEvent` if thresholds exceeded
- Rules are data-driven from contract terms

---

### 4.2 Application Layer (Use Cases)

**Use Case: `IngestTelemetryUseCase`**
```python
async execute(
    event_id: UUID,
    tenant_id: UUID,
    device_id: str,
    recorded_at: datetime,
    temperature_c: float,
    humidity_rh: float,
    status: str | None = None,
) -> IngestionResult:
```

**Flow:**
1. **Compute dedup key** from `device_id + recorded_at` → hash → compare against Redis cache
2. **If duplicate** → return `IngestionResult(idempotent=True, persisted=False)` → API returns `200 OK`
3. **If new event** → validate sensor readings via value objects
4. **Persist event** via SQLAlchemy repository with tenant scoping
5. **Cache event** in Redis for idempotency window (e.g., 24h)
6. **Trigger excursion check** → dispatch to `ProcessExcursionsUseCase`
7. **Emit audit event** → immutable audit trail

**Use Case: `ProcessExcursionsUseCase`**
- Consumes events from the persistence layer
- Evaluates excursion rules against contract terms
- Generates alerts/notifications if thresholds breached
- Emits `AuditEvent` for all alert actions

---

### 4.3 Infrastructure Layer (Adapters)

**Repository: `SQLAlchemyTelemetryRepository`**
- Implements `ITelemetryRepository` port
- All queries **mandatory** filter by `tenant_id`
- Upsert pattern for idempotency (INSERT ... ON CONFLICT DO NOTHING / DO UPDATE)
- Indexes on `(tenant_id, device_id, recorded_at)` for high-throughput queries

**Cache: `RedisDedupStore`**
- Implements `ICacheService` port
- Keys: `dedup:{tenant_id}:{hash(device_id+recorded_at)}` → `event_id`
- TTL: configurable (e.g., 24h) for idempotency window
- Supports atomic check-and-set to prevent race conditions

**OTP / Auth Integration:**
- Incoming events validated via access token `tenant_id` and `user_id`
- Events without valid auth rejected (`401 Unauthorized`)
- Correlation ID propagated from API middleware

---

### 4.4 API Layer (Presentation)

**Endpoint: `POST /v1/telemetry`**
```http
Authorization: Bearer <access_token>
Content-Type: application/json

{
    "device_id": "TRK-42-AB123",
    "recorded_at": "2026-11-27T10:30:00Z",
    "temperature_c": 4.2,
    "humidity_rh": 87.5,
    "status": "NORMAL"
}
```

**Response Models:**
- `200 OK` - `{ "idempotent": true, "persisted": true }` or `{ "idempotent": false, "persisted": true }`
- `400 Bad Request` - Invalid sensor values, missing fields
- `401 Unauthorized` - Missing/invalid auth token
- `403 Forbidden` - Valid token but wrong tenant
- `422 Unprocessable Entity` - Validation failures

**Middleware Integration:**
- `TenantContextMiddleware` extracts tenant from auth token
- `CorrelationIdMiddleware` assigns `X-Correlation-ID` to every request
- `RequestLoggingMiddleware` logs structured JSON with: `correlation_id`, `tenant_id`, `route`, `latency_ms`

---

## 5. Idempotency Implementation Detail

**Deterministic Dedup Key:**
```python
import hashlib
import uuid

def compute_dedup_key(device_id: str, recorded_at: datetime) -> str:
    """Deterministic hash from device_id + recorded_at."""
    payload = f"{device_id}:{recorded_at.isoformat()}"
    return hashlib.sha256(payload.encode()).hexdigest()[:32]
```

**Redis Cache Pattern (Atomic):**
```python
async def check_and_record_dedup(cache, tenant_id: str, dedup_key: str, window_seconds: int) -> bool:
    """
    Returns True if this is a NEW event, False if DUPLICATE.
    Uses Redis SETNX with EX for atomicity.
    """
    key = f"dedup:{tenant_id}:{dedup_key}"
    # Atomic check-and-set: only set if not exists
    result = await cache.client.set(key, "1", nx=True, ex=window_seconds)
    return result is not None  # True=new, False=duplicate
```

**Database Upsert (PostgreSQL):**
```sql
INSERT INTO telemetry_events (
    event_id, tenant_id, device_id, recorded_at,
    temperature_c, humidity_rh, status
) VALUES (
    :event_id, :tenant_id, :device_id, :recorded_at,
    :temperature_c, :humidity_rh, :status
)
ON CONFLICT (event_id) DO NOTHING
RETURNING event_id;
```

- If INSERT succeeds → new event, persist and process
- If ON CONFLICT → duplicate, return 200 OK without re-processing

---

## 6. High-Throughput Considerations (≥200 events/sec)

| Concern | Strategy |
|---|---|
| **Connection pooling** | SQLAlchemy `AsyncEngine` with `max_overflow=100`, `pool_size=20` |
| **Batch ingestion** | Accept `POST /v1/telemetry/batch` with up to 100 events per request |
| **Redis pipeline** | Use Redis Lua scripts or pipelines for atomic batch dedup checks |
| **Backpressure** | Rate limiting per tenant (configurable via `settings.RATE_LIMIT_TELEMERY_PER_MIN`) |
| **Circuit breaker** | Fail fast if DB/Redis unavailable, return `503 Service Unavailable` |
| **Connection throttling** | Rate limit middleware on `/telemetry` endpoint |

**Performance Targets:**
- Single event latency: ≤50ms (including validation + persistence + cache)
- Batch of 100 events: ≤200ms total (amortized ≤2ms per event)
- 99th percentile latency under sustained load

---

## 7. Testing Strategy

### 7.1 Unit Tests (≥80% coverage, zero external dependencies)
- `TelemetryEvent` value object validation
- `DedupKey` deterministic hashing
- Excursion rule evaluation against mock contract terms
- `IngestTelemetryUseCase` logic with mock repositories
- Idempotency: duplicate detection, window expiration

### 7.2 Integration Tests (TestContainerized PostgreSQL/Redis)
- Repository queries with tenant scoping
- Idempotency: duplicate submission returns 200 OK, no double-persist
- Excursion detection triggered correctly
- State transitions emit audit events

### 7.3 Load/Performance Tests
- sustained 200 events/sec for 5+ minutes
- Latency percentiles (p50, p95, p99)
- Idempotency correctness under concurrent submissions
- Cache miss/miss ratio under load

### 7.4 Acceptance Tests (AT Matrix)
- **AT-001**: Telemetry event persisting with correct tenant isolation
- **AT-002**: Duplicate event returns 200 OK without re-triggering alerts
- **AT-003**: Excursion detected when temperature exceeds contract terms
- **AT-004**: Events without valid auth rejected with 401
- **AT-005**: Cross-tenant event access returns 404 without leaking metadata

---

## 8. API Contract (OpenAPI)

```yaml
paths:
  /v1/telemetry:
    post:
      summary: Ingest a single telemetry event
      tags: [Telemetry]
      security:
        - bearerAuth: []
      requestBody:
        required: true
        content:
          application/json:
            schema:
              $ref: '#/components/schemas/TelemetryEventCreate'
      responses:
        '200':
          description: Event processed (may be idempotent)
          content:
            application/json:
              schema:
                type: object
                properties:
                  idempotent:
                    type: boolean
                  persisted:
                    type: boolean
        '400':
          $ref: '#/components/responses/BadRequest'
        '401':
          $ref: '#/components/responses/Unauthorized'
        '403':
          $ref: '#/components/responses/Forbidden'
        '422':
          $ref: '#/components/responses/UnprocessableEntity'

  /v1/telemetry/batch:
    post:
      summary: Ingest batch of telemetry events (max 100)
      tags: [Telemetry]
      security:
        - bearerAuth: []
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              properties:
                events:
                  type: array
                  items:
                    $ref: '#/components/schemas/TelemetryEventCreate'
                  maxItems: 100
      responses:
        '200':
          description: Batch processed
          content:
            application/json:
              schema:
                type: object
                properties:
                  results:
                    type: array
                    items:
                      $ref: '#/components/schemas/IngestionResult'
```

---

## 9. Observability (by Default)

**Structlog Fields (every log):**
- `timestamp` - ISO 8601
- `level` - debug/info/warning/error
- `correlation_id` - UUID from middleware
- `tenant_id` - from auth token
- `user_id` - from auth token
- `route` - `/v1/telemetry`
- `latency_ms` - request processing time
- `event_id` - when processing telemetry
- `status` - `OK`, `DUPLICATE`, `EXCURSION`, `ERROR`

**RED Metrics (exposed at `/metrics`):**
- **Rate**: Events received/sec, events processed/sec, duplicate rate (%)
- **Errors**: 400/401/403/422/500 counts per endpoint, excursion alert count
- **Duration**: Latency p50/p95/p99 per use case, DB query latency, cache latency

**Health Endpoints:**
- `/healthz` - Liveness: app running
- `/readyz` - Readiness: DB, Redis, MinIO connectivity

---

## 10. Deployment Checklist

- [ ] Environment variables configured (`TELEMETRY_DEDUP_TTL_SECONDS`, `TELEMETRY_MAX_BATCH_SIZE`, `TELEMETRY_RATE_LIMIT_PER_MIN`)
- [ ] Redis instance with persistence enabled
- [ ] PostgreSQL schema migration for `telemetry_events` table (tenant_id column, indexes)
- [ ] MinIO bucket with tenant-namespaced keys (if storing sensor attachments)
- [ ] OTP service configured for any alert notifications
- [ ] Monitoring/alerting on excursion detection thresholds
- [ ] Circuit breaker configs for DB/Redis failures
- [ ] Rate limiter policies per tenant tier

---

## 11. Migration Path from In-Memory to Production

1. **Current**: `build_in_memory_services()` used for tests
2. **Development**: `build_default_services()` with Redis + PostgreSQL
3. **Production**: `build_default_services()` with environment-configured credentials
4. **No code changes needed** - the architecture is adapter-pattern compliant; only `settings` and connection strings differ

---

*End of Action Plan*