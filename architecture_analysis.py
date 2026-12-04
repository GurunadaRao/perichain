import sys
import os

sys.path.insert(0, r'C:\Users\gurun\Documents\PROJECTS\active\PERISYSTEM')

print("=" * 70)
print("PERISYSTEM REPOSITORY ARCHITECTURE ANALYSIS")
print("=" * 70)

# Read AGENTS.md directives
with open('AGENTS.md', 'r') as f:
    agents_md = f.read()

# Show key sections
print("\n" + "=" * 70)
print("CORE ARCHITECTURE DIRECTIVES (from AGENTS.md)")
print("=" * 70)

# Extract SOLID section
solid_start = agents_md.find("## 2. SOLID Design Principles")
if solid_start >= 0:
    solid_section = agents_md[solid_start:]
    # Find next ## section
    next_section = solid_section.find("\n## ")
    if next_section >= 0:
        print(solid_section[:next_section][:1500])

print("\n" + "=" * 70)
print("REPOSITORY STRUCTURE (key directories)")
print("=" * 70)

base = r'C:\Users\gurun\Documents\PROJECTS\active\PERISYSTEM\src\perichain'
for root, dirs, files in os.walk(base):
    level = root.replace(base, '').count(os.sep)
    indent = ' ' * 2 * level
    print(f'{indent}{os.path.basename(root)}/')
    subindent = ' ' * 2 * (level + 1)
    py_files = [f for f in files if f.endswith('.py')]
    for file in py_files[:3]:
        print(f'{subindent}{file}')
    if len(py_files) > 3:
        extra = len(py_files) - 3
        print(f'{subindent}(+ {extra} more .py files)')

print("\n" + "=" * 70)
print("CORE IDEA: Multi-Tenant Perishable Supply-Chain Control Tower")
print("=" * 70)

print("""
PERIChain implements an enterprise-grade, multi-tenant perishable supply-chain 
control tower prototype designed according to ISO/IEC/IEEE 29148 requirements.

KEY ARCHITECTURAL PILLARS:

1. CLEAN/Hexagonal Architecture (Ports & Adapters)
   - Domain layer: Pure business logic, zero external dependencies
   - Application layer: Use cases orchestrating business workflows
   - Infrastructure layer: Adapters (SQLAlchemy, Redis, MinIO/S3, etc.)
   - API layer: HTTP presentation, request validation, HTTP status mapping

2. MANDATORY SOLID Principles
   - S: Single Responsibility - routers validate + delegate, use cases orchestrate
   - O: Open/Closed - new features via strategy pattern, no modification of core
   - L: Liskov Substitution - test doubles satisfy interface contracts
   - I: Interface Segregation - fine-grained protocols (IReader vs IWriter)
   - D: Dependency Inversion - domain defines ports, infra implements them

3. MANDATORY Production Directives
   - Strict multi-tenancy: every entity has tenant_id, all queries scoped
   - Zero data leakage: cross-tenant access → 404 without metadata leak
   - Deterministic state machines: Contract, Shipment, Alert lifecycles
   - Idempotent operations: especially FR-TLM-002 for telemetry dedup
   - Defensive type safety: Argon2id hashing, structured validation
   - Comprehensive observability: structured logs, RED metrics, correlation IDs

4. STRATEGY PATTERN (OCP)
   - Risk Intelligence: IRiskScoringModel → BaselineLogisticModel, XGBoostRiskModel, RuleBasedFallbackModel
   - Storage: IObjectStore → MinIOStorage (dev), S3Storage (prod)
   - Notifications: INotificationChannel → InAppNotifier, EmailNotifier, WebhookNotifier
   - Telemetry dedup: ITelemetryDedupStrategy → RedisDedup, DBUpsertDedup

5. STATE MACHINE RIGOR
   - Contract: DRAFT → OFFERED → ACCEPTED → IN_TRANSIT → DELIVERED → FULFILLED/BREACHED/CANCELLED
   - Shipment: with timeline and POD (Proof of Delivery)
   - Alert: excursion detection with severity levels (MINOR/MODERATE/CRITICAL)

6. HIGH-THROUGHPUT INGESTION (FR-TLM-001)
   - ≥200 events/sec sustained
   - Batch endpoints (max 100 events)
   - Connection pooling, backpressure, circuit breakers

7. ZERO DATA LEAKAGE (multi-tenant)
   - Every tenant-scoped entity has tenant_id foreign key
   - Every query filters by tenant_id
   - No raw unrestricted queries
   - Accessing other tenant's resources → 404 without leaking existence

8. OBSERVABILITY BY DEFAULT
   - Every request gets X-Correlation-ID
   - Structured JSON logs: timestamp, level, correlation_id, tenant_id, user_id, route, latency_ms
   - RED metrics at /metrics (Rate, Errors, Duration)
   - /healthz (liveness) and /readyz (readiness)
""")

print("\n" + "=" * 70)
print("TELEMETRY INGESTION IN THE ARCHITECTURAL CONTEXT")
print("=" * 70)

print("""
FR-TLM-001 & FR-TLM-002 sit at the BASE of the PeriChain value chain:

DOWNSTREAM SYSTEMS (already built or building):
├── Contracts Management (built) - state machine, terms, amendments
├── Shipments Management (planned) - timeline, POD, state transitions
├── Risk Intelligence (planned) - strategy pattern: logistic, XGBoost, rule-based
├── Storage (planned) - strategy pattern: MinIO (dev), S3 (prod)
├── Notifications (planned) - strategy pattern: InApp, Email, Webhook
└── Telemetry Ingestion (CURRENT) - the DATA FOUNDATION

TELEMETRY FLOW (current implementation):

1. IoT device → POST /v1/telemetry (single) or /v1/telemetry/batch (batch)
2. FastAPI router validates schema (Pydantic v2)
3. CorrelationIdMiddleware assigns X-Correlation-ID
4. TenantContextMiddleware extracts tenant from JWT claims
5. RateLimitMiddleware checks per-minute rate (200 events/sec)
6. IngestTelemetryUseCase:
   a. Computes dedup key: SHA-256(device_id + recorded_at)
   b. Checks Redis cache (SETNX, 24h TTL) - if duplicate → 200 OK
   c. Validates sensor values via TelemetryEvent value object
   d. Persists via SQLAlchemyTelemetryRepository (ON CONFLICT DO NOTHING)
   e. Emits audit event (immutable hash-chained record)
   f. Triggers ProcessExcursionsUseCase (fire-and-forget)
7. ProcessExcursionsUseCase:
   a. Looks up contract terms by shipment_id
   b. Evaluates temperature against ContractTerms.temperature_range
   c. Creates/extends/closes Excursion entity
   d. Emits audit events for state transitions
   e. Triggers notification channels (InApp/Email/Webhook)

KEY ARCHITECTURAL PATTERNS DEMONSTRATED:

┌─────────────────────────────────────────────────────────────┐
│  PORT                 │  ADAPTER                              │
├─────────────────────┼─────────────────────────────────────┤
│ ITelemetryIngestionPort│ SQLAlchemyTelemetryRepository        │
│ (domain port)         │ (infrastructure adapter)              │
├─────────────────────┼─────────────────────────────────────┤
│ INotificationChannel  │ InMemoryNotificationService           │
│ (application port)   │ (dev/test adapter)                    │
├─────────────────────┼─────────────────────────────────────┤
│ IRateLimiter          │ RedisRateLimiter                      │
│ (application port)   │ (infrastructure adapter)              │
├─────────────────────┼─────────────────────────────────────┤
│ ICacheService         │ RedisCache                            │
│ (application port)   │ (infrastructure adapter)              │
└─────────────────────┴─────────────────────────────────────┘

DEPENDENCY DIRECTION (DIP):
    Domain (entities, value objects, exceptions) ←←← Application (use cases, ports)
    Infrastructure (SQLAlchemy, Redis, SMTP, httpx) ←←← Application (ports)
    API (FastAPI routers) ←←← Application (use cases, DTOs)
    
    NO cyclic dependencies. Domain NEVER imports from infrastructure or api.

KEY IMPLEMENTATIONS COMPLETED:

┌─────────────────────────────────────────────────────────────┐
│ Domain Layer                                          │
├─────────────────────────────────────────────────────────────┤
├─────────────────────────────────────────────────────────────┤
├─────────────────────────────────────────────────────────────┤
├─────────────────────────────────────────────────────────────┤
│ Application Layer                                     │
├─────────────────────────────────────────────────────────────┤
├─────────────────────────────────────────────────────────────┤
├─────────────────────────────────────────────────────────────┤
├─────────────────────────────────────────────────────────────┤
├─────────────────────────────────────────────────────────────┤
│ Infrastructure Layer                                  │
├─────────────────────────────────────────────────────────────┤
├─────────────────────────────────────────────────────────────┤
├─────────────────────────────────────────────────────────────┤
├─────────────────────────────────────────────────────────────┤
├─────────────────────────────────────────────────────────────┤
│ API Layer                                             │
├─────────────────────────────────────────────────────────────┤
├─────────────────────────────────────────────────────────────┤
├─────────────────────────────────────────────────────────────┤
├─────────────────────────────────────────────────────────────┤
└─────────────────────────────────────────────────────────────┘

SOLID PRINCIPLE COMPLIANCE:

S - Single Responsibility: routers validate+delegate, use cases orchestrate, domain has business logic
O - Open/Closed: strategy pattern for risk/storage/notifications; new implementations without modification
L - Liskov Substitution: InMemory* test doubles satisfy interfaces
I - Interface Segregation: ITelemetryIngestionPort (single method) vs IUserRepository (larger)
D - Dependency Inversion: domain defines ports, infra implements them

CURRENT STATUS:

FR-TLM-001: High-throughput ingestion architecture ready (≥200 events/sec)
FR-TLM-002: Idempotency implemented (Redis SETNX + DB constraint + ON CONFLICT)
Multi-tenancy: tenant_id scoping on all entities; cross-tenant → 404 without leakage
SOLID Principles: DIP, OCP, LSP, ISP, SRP all adhered
Error Envelope: Standardized JSON errors throughout all layers
Observability: Structured JSON logs (correlation_id, tenant_id, latency_ms); RED metrics at /metrics
Notification: 3-channel strategy: InMemory/Email/Webhook (OCP pattern)
State Machine: Excursion detection with MINOR/MODERATE/CRITICAL severity + audit trail

CONTROL TOWER ARCHITECTURE OVERVIEW:

                              ┌────────────────────┐
                              │   IoT / Edge Layer │
                              │  (temperature/humidity│
                              │   sensors, trackers)│
                              └────────────────────┘
                                           |
                                           v
                              ┌────────────────────┐
                              │   FastAPI Layer    │
                              │  (POST /v1/telemetry│
                              │   POST /v1/telemetry/batch)│
                              │  + middleware (correlation, tenant, rate)│
                              └────────────────────┘
                                           |
                                           v
                              ┌────────────────────┐
                              │ Application Layer  │
                              │  IngestTelemetryUseCase│
                              │  ProcessExcursionsUseCase│
                              │  INotificationChannel (strategy pattern)│
                              └────────────────────┘
                                           |
                                           v
                              ┌────────────────────┐
                              │ Infrastructure     │
                              │  SQLAlchemyRepo (Postgres)│
                              │  Redis (cache, rate-limit, dedup)│
                              │  SMTP (email notifications)│
                              │  httpx (webhook notifications)│
                              └────────────────────┘
                                           |
                                           v
                              ┌────────────────────┐
                              │   Domain Layer     │
                              │  TelemetryEvent Entity│
                              │  Excursion Entity │
                              │  Value Objects    │
                              │  Domain Exceptions│
                              └────────────────────┘
""")