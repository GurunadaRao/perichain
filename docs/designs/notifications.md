# Notifications phase (Phase 6)

Status: approved 2026-12-09, built (migration 0011); email split out as Phase 6b.
Covers FR-NTF-001 (in-app centre) of the SRS. FR-NTF-002 (email queue) is split out below.

## What is missing today

Phases 4 and 5 left four places where a party only learns something by looking:

- a counter-offer or amendment is waiting for an answer;
- a delivery was marked and the buyer's 24-hour inspection window is running out;
- a shipment was assigned to a carrier, or a problem was reported;
- a contract was fulfilled and the party has not yet confirmed payment.

Nothing tells the party. `INotificationChannel` exists, but it is an unused stub for
excursion alerts (Phase 7) that prints to the console.

## Decisions to approve

1. **The inbox is derived, not stored.** Every contract event and shipment event
   already carries both parties' tenant ids and is readable by both parties under
   row-level security. The notification centre is a read of those events, other
   people's events only, newest first. No notification rows are written, so there is
   no cross-tenant write to secure, and no copy that can drift from the audit chain.
   Cost: the text is generic per action ("The seller proposed new terms"), because
   event payloads are not shown to the other party (disputes keep their reason
   private from the other side today).
2. **One read marker per tenant.** A tenant has exactly one user, so the marker is
   per tenant: `notification_cursors(tenant_id, last_read_at)`. "Mark all read" sets
   it to now. Unread count is the number of other-party events after it.
   No per-item read state.
3. **A "waiting on you" list, derived from current state.** Separate from the feed,
   because it is about what needs action now, and it disappears once you act:
   - an offer or counter-offer you must answer;
   - an amendment you must approve or decline;
   - a delivered shipment you must inspect, with the deadline;
   - a shipment assigned to you as carrier;
   - a fulfilled contract where you have not confirmed payment.
   This also removes the "buyer has to look" risk from Phase 4 without a scheduler.
4. **Which actions appear in the feed** (others' actions only):
   OFFERED, COUNTERED, ACCEPTED, REJECTED, CANCELLED, EXPIRED, DISPUTED, RESOLVED,
   amendment proposed/approved/declined/withdrawn, payment received/sent, SETTLED;
   shipment ASSIGNED, DECLINED, PICKED_UP, DELIVERED, PROBLEM, RESOLVED.
   Not in the feed: DEPARTED, ARRIVED and CHECKPOINT (noise, visible on the timeline).
   A carrier cannot read the contract, so it also hears of a shipment's DISPUTED,
   DISPUTE_CLOSED (the platform upheld the delivery) and CANCELLED from the shipment's
   own events. Buyer and seller hear of those from the contract, so they are not
   repeated for them. A carrier is never shown the contract id.
5. **Platform admin gets no feed.** The admin already has the dispute queue.
6. **Email is a separate step (6b), not part of this one.** See open question.

## API

| Endpoint | Notes |
|---|---|
| `GET /notifications` | Cursor-paged feed, newest first. Each item: kind, contract or shipment id, actor's business name, time, unread flag. |
| `GET /notifications/unread-count` | A single number, cheap enough to poll. |
| `POST /notifications/read` | Moves the marker to now. |
| `GET /notifications/pending` | The "waiting on you" list, with deadlines. |

All four need a verified, active business. A suspended business can still read them.

## Data

Migration 0011:
- `notification_cursors`: one row per tenant, forced row-level security, own row only.
- Indexes on the two event tables by party tenant and time, if the existing ones do not
  already cover the feed query.
- No change to event tables.

## Decision: email is Phase 6b

Designed in [notifications-email-worker.md](notifications-email-worker.md).

The SRS marks email as SHOULD: queued, with exponential retry and a dead-letter list.
That needs an outbox table and a background worker, and the project has no worker yet.
A worker would also fix the known gaps that are only checked on read today (the
inspection window closing, stock holds expiring).

- **Option A (recommended): in-app now, email as 6b.** Ship this design first. Then
  build the worker, outbox and email together, and move window and hold expiry onto it.
- **Option B: all of it now.** One larger phase.

## Out of scope

- Push notifications (needs the Flutter client).
- Webhooks (FR-NTF-003 is MAY).
- Excursion alerts and cold-chain escalation (Phase 7; the stub stays untouched).
- Per-user preferences, since a tenant has one user.

## Tests to prove

- A party sees the other party's events and never its own; a stranger sees nothing.
- A shipment's carrier sees the shipment's events and none of the contract's.
- Unread count rises with another party's action and drops to zero after `read`;
  the marker belongs to one tenant only.
- Each "waiting on you" item appears for the right party at the right state and is
  gone after the action (counter, amendment, inspection, payment).
- The inspection item shows the deadline.
- Excluded actions (DEPARTED, ARRIVED, CHECKPOINT) never appear.
- Row-level security introspection lists the new table's policies; migration round-trips.
- Role matrix: every new route is covered; a suspended business can read.
