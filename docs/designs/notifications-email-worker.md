# Phase 6b: background worker and email notifications

Status: approved 2026-12-10. Date: 2026-12-09.
Covers FR-NTF-002 of the SRS (queued email with exponential retry and a dead-letter list).
Follows [notifications.md](notifications.md), which built the in-app centre.

## What is missing today

- **Nobody is pushed anything.** A party learns of a counter, a delivery or a dispute
  only by opening the app.
- **Two deadlines only run when someone looks.** A delivery nobody inspects is accepted
  only when the buyer or seller next reads their contracts or shipments. Stock held for a
  contract past its delivery window is released only when the seller opens its listings.
  A party who never looks keeps the hold or the open window forever.
- **Those two actions are blamed on whoever looked.** An automatic acceptance is recorded
  under the tenant that happened to trigger it, which can be the seller.

One new process fixes all three.

## Decisions to approve

1. **A worker process.** `python -m perichain.cli run-worker` runs a loop (every 60
   seconds, a setting). Each tick runs four jobs in order: accept lapsed deliveries,
   release lapsed stock holds, queue emails for new events, send due emails. Each item
   is its own transaction, so one bad row is logged and skipped, not fatal.
   Only one worker acts at a time: it takes a PostgreSQL advisory lock, so a second copy
   idles. Docker Compose gets a `worker` profile.
   The read-time settling in the API **stays**: it is immediate for the person looking,
   and the worker only covers people who do not look. Both check the state under the
   contract row lock, so running twice does nothing twice.
2. **How the worker gets past row-level security.** A new scope, `worker`, with
   **read-only, narrow** policies: shipments in DELIVERED, contracts in OFFERED,
   NEGOTIATING or ACCEPTED, the two event tables, and its own two tables. The worker
   uses it only to find what is due. It then does the real work in the affected tenant's
   own scope, through the existing use cases, so there is **no new write path**.
   Rejected: a database role that bypasses row-level security (reads and writes
   everything, which defeats forced RLS), and `SECURITY DEFINER` functions (rejected
   already in the paper plan). The existing `system` scope is used to read a tenant's
   owner user and email address.
   Only the worker entrypoint can set the scope; no token or request field reaches it.
3. **Automatic actions are recorded under the party whose silence caused them.**
   An accepted-by-lapse delivery is recorded under the buyer, a released hold under the
   seller, each with that tenant's owner user, and the event payload carries
   `"source": "WORKER"` so an audit can tell them from a person's act.
4. **Which events send an email.** Only those that create something waiting on the
   recipient or a deadline: OFFERED, COUNTERED, AMENDMENT_PROPOSED, shipment ASSIGNED
   (to the carrier), shipment DELIVERED (to the buyer, naming the 24-hour window),
   DISPUTED, AUTO_ACCEPTED, EXPIRED and RESOLVED. Everything else stays in-app only.
   The recipient is the other party's owner user; the actor is never emailed about its
   own act. The text is the in-app text plus "Open PeriChain to respond." It carries no
   terms, prices or dispute reasons.
5. **A tenant can turn email off.** `GET` and `PUT /notifications/preferences`
   (`{"email": true|false}`), default on. It is a column on `notification_cursors`.
   The in-app centre is unaffected.
6. **A Postgres outbox, not Redis.** `email_outbox`: one row per event and recipient
   (unique on the pair, so a rescan queues nothing twice), the rendered subject and
   body, status PENDING, SENT or DEAD, attempt count, next attempt time and the last
   error type. The recipient's address is looked up when sending, never stored.
7. **Retry and dead letter.** A failure waits 1 minute, 5 minutes, 30 minutes, 2 hours,
   then 12 hours; the sixth failure marks the row DEAD. Success is judged by the Apps
   Script reply body, as for codes (it answers HTTP 200 even on failure). A platform
   admin can list dead rows and requeue one: `GET /admin/notifications/dead` and
   `POST /admin/notifications/dead/{id}/requeue`.
8. **A daily cap.** Apps Script limits recipients per day (100 on a gmail.com account),
   and verification codes share that quota. `EMAIL_DAILY_LIMIT` (default 80) stops
   notification sends for the day; the rows wait for the next day instead of failing.
9. **Finding new events safely.** A watermark in `worker_state` records the newest event
   queued. A transaction that commits late can carry an older timestamp than events
   already seen, so each scan reaches back 5 minutes; the unique key makes the overlap
   harmless. Limit: a transaction open for more than 5 minutes could be missed. Requests
   do not live that long.
10. **Local and test runs send nothing real.** With no `EMAIL_SCRIPT_URL` (as under
    `APP_ENV=local`) a logging sender stands in, as it does for codes. Staging and
    production already refuse to start without the Apps Script settings.
11. **The worker reports on itself.** Each tick writes a heartbeat and its counts to
    `worker_state`; `GET /admin/worker` returns the heartbeat age, the last tick's
    counts and the outbox depth by status. A heartbeat that goes stale is the alert.

## Data

Migration 0012:
- `email_outbox`, `worker_state`: forced row-level security; readable and writable by
  the worker scope, and the outbox readable by the platform admin for the dead list.
  A tenant cannot see either.
- `notification_cursors` gains `email_enabled BOOLEAN NOT NULL DEFAULT TRUE`.
- `worker` scope SELECT policies on shipments, contracts, `contract_events` and
  `shipment_events`, each limited to the rows the jobs need.
- An index on `shipments (delivered_at)` where the state is DELIVERED, if the plan needs it.

## Out of scope

- Push, SMS and webhooks (FR-NTF-003 is MAY); a digest email; per-event preferences.
- Running several workers at once. The advisory lock keeps one active; that is enough
  for this load.
- Excursion alerts and escalation (Phase 7); the old `INotificationChannel` stub stays.
- Email content beyond one line of text.

## Tests to prove

- A delivery past its window is accepted with no one reading, under the buyer, with
  `source: WORKER`, a compliance report written once, and the seller told.
- A hold past its delivery window is released with no one reading, under the seller.
- Running a tick twice, or with the API also settling, changes nothing the second time.
- An event queues one email per recipient, never to its own actor, never twice on a
  rescan, and none for events outside the list; none when the tenant opted out.
- A failure backs off on the schedule and the sixth marks the row DEAD; a success
  stops retrying; the daily cap holds rows without failing them.
- The admin lists and requeues a dead row; a tenant cannot see the outbox or the
  worker tables, and cannot set the worker scope through any request.
- The worker scope can read nothing outside the narrow rows, and cannot write.
- Two workers: the second takes no lock and does nothing.
- A bad row does not stop the rest of the tick.
- Row-level security introspection lists the new policies; migration round-trips; the
  role matrix covers the new routes.
