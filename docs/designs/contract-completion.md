# Contract completion phase (Phase 5)

Status: approved 2026-12-09, built (migration 0010).
Covers FR-CON-002, FR-CON-004 and FR-CON-005 of the SRS.

## What is missing today

- A contract can only be offered, then accepted or rejected. The other side cannot
  answer with different terms, and a draft cannot be edited. The state machine
  already has `OFFERED -> NEGOTIATING`; nothing uses it.
- Terms are fixed once accepted. Real deals change (quantity, delivery window).
- The penalty rates in the terms are stored and never used. Nothing checks a
  delivery against its contract.
- `SETTLED` exists in the state machine but nothing reaches it.

## Decisions to approve

1. **Negotiation by counter-offer.** The party who did not send the latest version
   may accept, reject, or counter with new terms. Each counter is a new immutable
   version and passes the turn back. **At most 5 versions** before the only choices
   are accept or reject. Stock: nothing is reserved during negotiation. Stock is
   reserved when a version is accepted, as today.
2. **Amendments only before pickup** (contract ACCEPTED, no shipment picked up).
   Either party proposes new terms; the other approves or declines; it needs both.
   Pickup and later are frozen, because stock has left and a carrier is moving.
   A quantity increase re-checks stock and re-reserves; if the seller is short, the
   approval is refused. A change of product category is not allowed.
3. **What a delivery is checked against** (the compliance report):
   - **Delay:** delivery time against the end of the delivery window, in whole hours.
   - **Quantity:** received kg (from the buyer's proof) against contracted kg.
   - **Grade:** the buyer's proof gains a received-grade field, compared with the
     contracted grade. Today the proof only has free-text "condition".
   - **Temperature:** reported as *not measured* until Phase 7 supplies readings.
4. **Penalties are computed, not collected.** Payments are out of scope, so the
   report states the amount owed: `received_kg x price`, minus
   `delay_hours x penalty_per_hour_delay`. A short delivery lowers the amount rather
   than breaching the contract. No money moves; both parties see the same statement.
5. **Settlement is confirmed by both parties.** After FULFILLED, the seller records
   "payment received" and the buyer records "payment sent"; when both have, the
   contract becomes SETTLED. This is the only way to reach SETTLED. No cap on how
   long that takes.

## Lifecycle

| Action | Who | Contract |
|---|---|---|
| offer | initiator | DRAFT -> OFFERED (as today) |
| counter (new terms) | the party who did not send the latest version | OFFERED -> NEGOTIATING (a new version) |
| accept | the party who did not send the latest version | OFFERED or NEGOTIATING -> ACCEPTED, stock reserved |
| reject, cancel | as today | CANCELLED |
| propose amendment | either, while ACCEPTED and not picked up | stays ACCEPTED, amendment PENDING |
| approve amendment | the other party | new version becomes the active terms |
| decline or withdraw amendment | other party / proposer | amendment closed |
| compliance report | automatic, when the contract reaches FULFILLED or a dispute resolves | report stored |
| confirm payment | seller: received, buyer: sent | FULFILLED -> SETTLED once both |

- Only one open amendment at a time. A cancel or pickup closes it.
- A counter or amendment must keep the same product category.
- The report is computed once, from the contract's active terms and the shipment
  record, and then stored so it cannot drift if data changes later.
- A resolved dispute produces a report too. The admin sees it before deciding.
- No scheduled worker: nothing here needs one.

## API

| Endpoint | Notes |
|---|---|
| `POST /contracts/{id}/counter` | terms, optional note |
| `GET /contracts/{id}/versions` | version history: terms, who proposed, status |
| `POST /contracts/{id}/amendments` | terms, reason |
| `POST /contracts/{id}/amendments/approve`, `decline`, `withdraw` | Only one amendment is open at a time, so none carries a number. `decline` and `withdraw` do the same thing; the actor decides which it is. |
| `GET /contracts/{id}/compliance` | the stored report, parties and admin (disputed only) |
| `POST /contracts/{id}/settlement` | No body. The caller's role decides: seller records received, buyer records sent. |

`accept` stays as is and works from NEGOTIATING. Existing responses gain
`awaiting_party` so a screen knows whose turn it is.

## Data

Migration 0010:
- `contract_versions` already exists: add `proposed_by_tenant_id`, `kind`
  (`COUNTER` or `AMENDMENT`) and the decision status. Existing rows are the
  initial version.
- `contract_compliance`: one row per contract, written once. Delay hours, contracted
  and received kg, contracted and received grade, temperature status, amount
  before and after penalties.
- `contract_settlements`: one row per party per contract.
- Forced row-level security on both new tables; platform sees only disputed ones.
- Contract state check gains no new states.

## Out of scope

- Payment processing and any real money movement (SRS excludes it).
- Temperature penalties (need Phase 7 readings; the report leaves a slot).
- Notifications that a counter or amendment is waiting (Phase 6).
- Late delivery as breach: it is a penalty only, unless someone disputes.
- Multi-party amendments (carriers are not contract parties).

## Tests to prove

- Counter alternates between parties; the sender cannot answer its own version;
  the sixth version is refused.
- Accepting a counter reserves stock for the accepted terms; short stock refuses.
- An amendment needs the other party; approval re-reserves; a quantity rise past
  stock is refused; amendments are refused after pickup.
- A cancel or pickup closes an open amendment.
- The report matches hand-computed delay, shortfall and amount; it is written once.
- A dispute resolution stores a report the admin can read; a stranger cannot.
- Settlement needs both confirmations, each only by the right party, once.
- Row-level security introspection lists the new policies; migration round-trips.
- The old accept-from-OFFERED flow still passes unchanged.
