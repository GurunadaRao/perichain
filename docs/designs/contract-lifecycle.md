# Contract lifecycle after acceptance

## Built: fulfilment

| Action | Who | From | To | Stock |
|---|---|---|---|---|
| `POST /contracts/{id}/ship` | seller | ACCEPTED | IN_TRANSIT | reserved quantity leaves the listing |
| `POST /contracts/{id}/receive` | buyer | IN_TRANSIT | FULFILLED | none |

No migration: the state machine already had these states. Stock is consumed at
shipping because that is the seller's own request, so plain tenant RLS covers it.
A consumed reservation is stored as `RELEASED`; the `SHIPPED` event is the record.
Cancel is refused once goods are in transit.

As with accept, "who may ship or receive" is enforced in the use case, not by RLS.

## Built: disputes (migration 0007)

| Action | Who | From | To |
|---|---|---|---|
| `POST /contracts/{id}/dispute` (reason) | either party | IN_TRANSIT | DISPUTED |
| `GET /admin/disputes` | platform admin | | |
| `POST /admin/disputes/{id}/resolve` (outcome, note) | platform admin | DISPUTED | FULFILLED or BREACHED |

The platform can see a contract and its events only after a dispute was raised on
it. A party cannot cancel a disputed contract. Resolving moves no stock; the
seller edits the listing if goods come back. Payments and penalties are not applied.

The admin sees the dispute reason. The other party sees that a dispute was raised,
not the reason text (event payloads are not returned to parties).

## Stock hold expiry

Cancelling a contract that holds stock after its delivery window has closed is
recorded as `EXPIRED` instead of `CANCELLED`, so the other party can see why the
hold ended.

When a seller opens its listings, any of its offered or accepted contracts that
still hold stock past the window are cancelled this way. There is no scheduled
worker, so a seller who never looks keeps the hold.

## Not built, needs your decision

1. **Amendments.** May terms change after acceptance? A quantity change has to
   re-reserve stock.

## Suspension (migration 0008)

`POST /admin/businesses/{tenant_id}/suspend` and `/reinstate` (reason required,
audited). A suspended business leaves search and cannot create, offer or accept
contracts or change listings; it can still cancel, ship, receive and dispute. The
database refuses any status change from outside platform scope.

Limit: a counterparty can still accept an offer the business sent before it was
suspended, because one tenant cannot read another's status.
