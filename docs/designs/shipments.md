# Shipments phase (Phase 4)

Status: approved 2026-12-08, built.
Covers FR-SHP-001 to 004 of the SRS.

## What changes

Today a seller marks a contract shipped and a buyer marks it received. This phase
puts a shipment between those two: a carrier, a timeline, and a proof of delivery
that the buyer fills in **before** the contract is fulfilled.

## Decisions to approve

1. **Logistics providers do not trade.** They lose contract, search and listing
   access and gain shipment access. They keep their own profile and location.
2. **One shipment per contract.** No split or partial loads.
3. **Carrier** is the seller, the buyer, or an approved logistics provider.
4. **Inspection window: 24 hours** after the carrier marks delivery. If the buyer
   records nothing, the delivery is accepted. Risk: until notifications exist
   (Phase 6) the buyer has to look. The length is a setting.
5. **`/contracts/{id}/ship` and `/receive` are removed.** Keeping them would let a
   delivery skip proof. Assumes no live contracts are in transit.

## Lifecycle

| Action | Who | Shipment | Contract |
|---|---|---|---|
| create | seller | PLANNED | stays ACCEPTED |
| assign carrier | seller | ASSIGNED | |
| decline | carrier, before pickup | back to PLANNED | |
| pickup | seller | PICKED_UP | IN_TRANSIT, stock leaves the listing |
| depart | carrier | IN_TRANSIT | |
| arrive | carrier | ARRIVED | |
| deliver | carrier | DELIVERED, window starts | |
| proof: accepted | buyer, any time after pickup | CLOSED | FULFILLED |
| proof: rejected | buyer, any time after pickup | EXCEPTION | DISPUTED |
| window passes | automatic | CLOSED | FULFILLED |
| report problem | any of the three | EXCEPTION | unchanged |
| clear problem | whoever reported it | previous state | unchanged |
| admin resolves dispute | admin | CLOSED if fulfilled, CANCELLED if breached | FULFILLED or BREACHED |

- Pickup is the seller's action because only the seller's session can move the
  seller's stock under row-level security.
- Cancelling a contract before pickup cancels its shipment in the same transaction.
- A dispute raised on the contract puts the shipment in EXCEPTION, so a carrier
  (who cannot see the contract) stops being able to advance it.
- A problem report does not block the buyer's proof.
- The window is checked when the buyer or seller reads the shipment or contract.
  There is no scheduled worker, the same approach as expired stock holds.
- RESOLVED is recorded as a timeline event, not a state the shipment rests in.

## API

| Endpoint | Notes |
|---|---|
| `GET /carriers` | approved logistics providers, nearest first |
| `POST /contracts/{id}/shipment` | vehicle number, driver name and phone, planned pickup |
| `GET /shipments`, `GET /shipments/{id}` | only those you take part in |
| `POST /shipments/{id}/assign` | `SELLER`, `BUYER`, or a carrier profile id |
| `POST /shipments/{id}/decline`, `pickup`, `depart`, `arrive`, `deliver` | |
| `POST /shipments/{id}/checkpoints` | latitude, longitude, note |
| `POST /shipments/{id}/problem`, `problem/clear` | reason required |
| `GET /shipments/{id}/events` | timeline with chain check |
| `POST /shipments/{id}/photos` | returns a short-lived upload grant |
| `POST /shipments/{id}/proof` | quantity received, condition, accept or reject, notes, photo keys |

Repeating an action returns the current shipment and adds no second event, as
contract actions do now.

## Data (migration 0009)

- `shipments`: contract id (unique), buyer, seller and carrier tenant ids, state,
  state to resume after a problem, vehicle and driver, a copy of what the carrier
  needs (commodity, quantity, temperature range, pickup and delivery points,
  delivery window, party names), delivered-at time. **No price or penalties.**
- `shipment_events`: insert-only hash chain, hashed the same way as contract
  events.
- `delivery_proofs`: one per shipment, insert-only.
- `carrier_directory`: public name and location of approved logistics providers.
  Needed because search today only lists businesses that have stock. Rebuilt on
  approval, location change and suspension.

Access: row-level security lets the buyer, seller and carrier read a shipment.
Only the seller creates one. Who may take which action is enforced in the use
case, as for contracts. A trigger keeps the contract and parties fixed, and the
carrier fixed after pickup. The platform sees a shipment only if its contract was
disputed.

## Photos

The storage port exists but has no adapter, so one is built for MinIO. JPEG or
PNG, 5 MB each, at most 5, limits enforced by the upload grant itself. Keys sit
under the buyer's tenant. Downloads are short-lived links issued after the API
checks you are a party.

## Build order

Each step ends with `scripts/verify.sh`.

1. Shipment states, migration, access policies.
2. Create, assign and progress endpoints; remove `ship` and `receive`.
3. Proof of delivery, inspection window, dispute and cancel links.
4. Photo storage.
5. Logistics provider permissions and carrier directory.

Step 5's directory is needed before an outside carrier can be assigned; steps 2
to 4 work with the seller or buyer carrying.

## Must be proven by tests

- A fourth business cannot see a shipment, its events or photos.
- A carrier never sees price or penalties and cannot change a contract.
- Pickup twice moves stock once.
- A contract cannot reach FULFILLED without a proof or a lapsed window.
- A rejected proof opens a dispute; the admin's decision closes both records.

## Not in this phase

Temperature readings and alerts (Phase 7, which attaches to the shipment id),
notifications, penalty or payment calculation, route planning, stock batches.
Late delivery is derivable from delivered-at and the window; scoring it comes later.
