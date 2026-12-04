# Antigravity Global Project Context & Rules

This project follows the strict engineering standards, SOLID principles, and clean architectural guidelines defined in [AGENTS.md](file:///c:/Users/gurun/Documents/PROJECTS/active/PERISYSTEM/AGENTS.md).

Key Invariants:
1. **SOLID Principles Enforced:** Pure Domain entities, isolated Use Cases, Abstract Ports (Protocols), and Infrastructure Adapters.
2. **Tenant Isolation:** Every query, cache key, and storage object must be scoped by `tenant_id`. Zero cross-tenant data leaks.
3. **State Machine Rigor:** Contracts and shipments must transition only through permitted lifecycle states; invalid transitions yield `409 Conflict`.
4. **Idempotent Ingestion:** Telemetry and webhook events must be deduplicated deterministically.
5. **Observability:** Structured JSON logs with correlation IDs, OpenTelemetry tracing, and Prometheus metrics.

