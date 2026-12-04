# PeriChain Research Synthesis & Single Source of Truth (SSOT)

> **Core Research Reference:**  
> Hussain, S.M., Balakrishna, A., Naidu, K.T.N., Pareek, P., Malviya, N., & Reis, M.J.C.S. (2025). *Enhancing Supply Chain Efficiency in India: A Sustainable Framework to Minimize Wastage Through Authentication and Contracts.* **Sustainability**, 17(3), 808.  
> DOI: [10.3390/su17030808](https://doi.org/10.3390/su17030808) | Open Access (MDPI)  
> Stored locally at: [`docs/RESEARCH.pdf`](file:///c:/Users/gurun/Documents/PROJECTS/active/PERISYSTEM/docs/RESEARCH.pdf)

---

## 1. Executive Summary & Problem Formulation

### 1.1 The Macroeconomic Problem
According to the **Food and Agriculture Organization (FAO)** of the United Nations and **NITI Aayog (Government of India)**:
- **~40% of India's annual food production is lost or wasted** between harvest and consumption.
- Financial loss exceeds ₹92,651 crore ($11B+ USD) annually due to cold chain deficiencies, fragmented logistics, delayed dispatch, and lack of direct contract connections between raw material producers (farmers) and processors/retailers.
- Inefficiencies stem primarily from:
  1. **Information Asymmetry & Middlemen:** Farmers lack direct, verified discovery channels to reputable buyers, resulting in distress selling or product spoilage.
  2. **Absence of Formal, Auditable Contracts:** Oral or loose commitments frequently fail under market price volatility.
  3. **Inadequate Cold-Chain & Environmental Traceability:** Lack of continuous IoT telemetry and geographic proximity optimization.

### 1.2 Research Objectives
The research paper establishes a sustainable, transparent, two-way supply-chain network incorporating:
1. **Multi-Factor Authenticated Stakeholder Identity:** Eliminating fraud and establishing verifiable reputations.
2. **Contract-Driven Network:** Enabling participants to discover, negotiate, formalize, and track contractual agreements.
3. **Geographic Proximity & AI-Driven Recommendation Engine:** Matching producers, processors, cold storage operators, and retailers using geospatial proximity, role affinity, and portfolio matching.
4. **Empirical Benchmarking of Relational vs. Document Storage:** Measuring query performance, connection pooling (PgBouncer), and throughput under real supply chain workloads.

---

## 2. Core Methodological Modules & Mathematical Formulations

```mermaid
flowchart TD
    subgraph IdentityModule["Module 1: Authentication & Verification"]
        A[User Registration / Phone Auth] --> B[Two-Factor Authentication / OTP]
        B --> C[Role-Based Credential Verification]
        C --> D[Verified Stakeholder Profile]
    end

    subgraph DecisionEngine["Decision & Recommendation Engine"]
        D --> E[Geographic Distance Calculation: Haversine]
        D --> F[National / Regional Domain Context]
        D --> G[Interest & Capability Vector Matching: Cosine Similarity]
        E & F & G --> H[Composite Score S_total]
    end

    subgraph ContractModule["Module 2: Contracts & Social Network"]
        H --> I[Proximity-Based Discovery & Feed]
        I --> J[Contract Proposal & SLA Terms]
        J --> K[Formalized Digital Contract]
        K --> L[Telemetry & Milestone Execution]
    end
```

### 2.1 Geospatial Proximity Model (Haversine Formulation)
To connect nearby stakeholders and minimize transit time for perishables:

1. **Haversine Distance ($d$):**
   $$d = 2 \cdot R \cdot \arcsin(\theta)$$
   Where:
   - $R \approx 6,371 \text{ km}$ (Earth's mean radius)
   - $\theta = \sqrt{\sin^2\left(\frac{\text{lat}_2 - \text{lat}_1}{2}\right) + \cos(\text{lat}_1) \cdot \cos(\text{lat}_2) \cdot \sin^2\left(\frac{\text{lon}_2 - \text{lon}_1}{2}\right)}$

2. **Proximity Score ($S_{\text{geo}}$):**
   $$S_{\text{geo}} = \frac{1}{d + 1}$$
   *(The $+1$ denominator prevents division by zero when coordinates coincide and ensures $0 < S_{\text{geo}} \le 1$.)*

### 2.2 Regional / National Context Priority ($S_{\text{nat}}$)
Prioritizes domestic and state regulatory compliance:
$$S_{\text{nat}} = \begin{cases} 1 & \text{if both parties operate within the same regulatory/national jurisdiction} \\ 0 & \text{otherwise} \end{cases}$$

### 2.3 Domain & Interest Affinity ($S_{\text{int}}$)
Calculated by taking the cosine similarity between the current user's requirement/interest vector $\vec{I}_{\text{current}}$ and a candidate partner's capability vector $\vec{I}_{\text{other}}$:
$$S_{\text{int}} = \frac{\vec{I}_{\text{current}} \cdot \vec{I}_{\text{other}}}{\|\vec{I}_{\text{current}}\| \cdot \|\vec{I}_{\text{other}}\|}$$

### 2.4 Composite Recommendation Score ($S_{\text{total}}$)
The final partner recommendation and feed ranking score combines all three dimensions:
$$S_{\text{total}} = w_{\text{geo}} \cdot S_{\text{geo}} + w_{\text{nat}} \cdot S_{\text{nat}} + w_{\text{int}} \cdot S_{\text{int}}$$
*Where weights satisfy $w_{\text{geo}} + w_{\text{nat}} + w_{\text{int}} = 1.0$. For perishable items with short shelf life, $w_{\text{geo}}$ is heavily weighted ($0.50$ to $0.60$).*

---

## 3. Database Architecture & Benchmarking Insights

The research conducts empirical performance benchmarks comparing relational (PostgreSQL / Supabase) and document-oriented (Firebase / Firestore) architectures under simulated supply chain workloads:

### 3.1 PostgreSQL Query Latency & Pooling Findings (from Paper Tables 6 & 7)
| Component / Role | Share of Calls | Call Volume | Mean Latency | Max Latency | Observations |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **PostgreSQL Engine** | 48.3% | 1,546 calls | 27.82 ms | 72.29 ms | ACID contract state mutations, relational queries. |
| **Authenticator** | 19.0% | 39 calls | 429.87 ms | 1,265.50 ms | High latency during uncached cryptographic verification. |
| **Authenticated Client** | 7.7% | 1,492 calls | 1.17 ms | 4.66 ms | Fast cached token reads and tenant context lookups. |
| **PgBouncer Pooler** | 5.4% | 1,620 calls | 2.87 ms | 20.70 ms | Drastically minimizes database connection handshake overhead. |

### 3.2 Key Architectural Takeaways for PeriChain
1. **Connection Pooling is Non-Negotiable:** PgBouncer or SQLAlchemy async connection pooling (`pool_size=20, max_overflow=10`) is mandatory to maintain sub-5ms query performance under concurrent load.
2. **Auth Token & Session Caching:** Because authentication token validation and user profile verification exhibit up to 400ms+ latency if performed via cold database queries, PeriChain must cache validated JWT claims and tenant roles in Redis (TTL ~ 15 minutes).
3. **Read vs. Write Distribution:** Supply chain network operations exhibit strong read dominance (>85% read queries for feeds, profiles, and contract terms vs. writes). Read replicas and Redis key-value caching optimize throughput.

---

## 4. Regulatory & Compliance Framework (India & Global)

The research highlights key regulatory bodies governing perishable logistics in India:

1. **FSSAI (Food Safety and Standards Authority of India):**
   - Mandates strict temperature thresholds and traceability for perishable food commodities.
   - Excursion logging and cold-chain compliance reports serve as legal evidence during spoilage disputes.
2. **NITI Aayog National Logistics Policy:**
   - Calls for just-in-time inventory, cold-chain digitization, and centralization of distribution to reduce post-harvest waste.
3. **APMC & Contract Farming Regulations:**
   - Formal digitized contracts with transparent price discovery provide protection to agricultural producers against unfair cancellations.
4. **Digital Personal Data Protection (DPDP) Act 2023:**
   - Requires robust multi-tenant data isolation, credential encryption, and auditability.

---

## 5. Direct PeriChain Implementation Mapping

The concepts from this research paper are directly translated into PeriChain's clean hexagonal architecture:

| Research Concept (`RESEARCH.pdf`) | PeriChain Architectural Component | File Location |
| :--- | :--- | :--- |
| **Module 1: Authentication & Verification** | Multi-tenant JWT auth, Argon2id hashing, 2FA OTP verification, RBAC | `src/perichain/api/v1/auth/`, `src/perichain/infrastructure/persistence/user_repository.py` |
| **Module 2: Contracts Management** | `Contract` aggregate, State Machine (`DRAFT` → `OFFERED` → `ACCEPTED` → `IN_TRANSIT` → `FULFILLED`) | `src/perichain/domain/contracts/`, `src/perichain/application/contracts/` |
| **Decision Algorithm & Haversine Matching** | `MatchDemandUseCase`, Geospatial scoring (`S_geo`, `S_nat`, `S_int`, `S_total`) | `src/perichain/application/matching/`, `src/perichain/domain/catalog/` |
| **PostgreSQL + Connection Pooling** | SQLAlchemy Async Engine, PgBouncer compatibility, tenant-scoped repositories | `src/perichain/infrastructure/database/`, `src/perichain/infrastructure/persistence/` |
| **Cold-Chain Telemetry & Excursions** | High-throughput telemetry ingestion (200+ ev/s), shelf-life kinetic decay | `src/perichain/domain/telemetry/`, `src/perichain/application/telemetry/` |
| **Regulatory & Audit Trails** | Immutable `AuditEvent` logs on all state transitions, FSSAI compliance exports | `src/perichain/domain/common/events.py`, `src/perichain/api/v1/shipments/` |

---
*Document Version: 1.0 — Anchored as the core Single Source of Truth for PeriChain.*
