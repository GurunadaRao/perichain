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

## Not built, needs your decision

1. **Disputes and breach.** If the buyer never confirms, or goods arrive bad, the
   contract stays IN_TRANSIT. Who may declare a breach, and who resolves it?
2. **Reservation expiry.** How long may an accepted contract hold stock? Needs a
   scheduled worker, which the backend does not have.
3. **Amendments.** May terms change after acceptance? A quantity change has to
   re-reserve stock.
