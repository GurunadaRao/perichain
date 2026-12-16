# Work Log: Phase 2 (Geo registry, listings and search)

*   **Plan:** `docs/designs/paper-backend-plan.md`, Phase 2
*   **Closed:** 2026-12-06
*   **Overall status: DONE.** Live PostgreSQL 16 and Redis. **324 passed, 0 failed** (Phase 1b ended at 303). `ruff` clean. `mypy src`: same 28 errors in 10 files as before, none new.

## Task log

| Task | Summary | Action required | Remarks | Status |
|---|---|---|---|---|
| Geocoder | `IGeocoder` port; `PinCentroidGeocoder` reads `pin_centroids.csv`. Unknown PIN or non-India country returns "unknown". Coordinates outside India, (0,0) and NaN are rejected. | **Replace the seed CSV** with a licensed full India PIN dataset. | The shipped file has 15 hand-entered, approximate city-centre PINs and says so in its header. It is dev and test data, not a source of truth. | Done, data is a placeholder |
| Approval geocodes | Approving a registration now looks up the PIN and stores latitude, longitude and `geocode_status` (OK or FAILED). | None. | Unknown PIN still approves the business (VERIFIED) but it is not searchable. | Done |
| Listings | `listings` table (one per tenant and product), tenant-only RLS: no platform, no other tenant, no system. `POST/GET /registry/listings` set and read your own stock. Needs an approved business. | None. | Reserved stock is kept when you change the amount. 6 product categories in a constant. | Done, verified live |
| Public search rows | Every listing or location change rebuilds that tenant's `match_candidates` rows in the same transaction. Only a VERIFIED, geocoded business projects any. | None. | Rows hold public fields only: name, country, coordinates, category, free kg. | Done, verified live |
| Profile route | `GET /registry/profile`, `PUT /registry/profile` (move: address, PIN, state). Name and GSTIN/land id are not editable here. | None. | Fixing a bad PIN makes existing listings searchable with no re-entry (tested). | Done |
| Migration 0005 | Adds profile coordinates and `listings`. `match_candidates`: unique per (tenant, profile, category); old system/platform insert policy replaced by owner write (VERIFIED rows backed by a VERIFIED profile only) plus platform full write; UPDATE and DELETE added. | Run `alembic upgrade head`. | It empties `match_candidates` (nothing wrote to it before). Round trip to base and back passes. | Done |
| Tests | 21 new: geocoder, India bounds, one-hot vectors, listing rules, approval to cross-tenant search, privacy of search output, unknown PIN, relocation; live: forged rows refused, unverified owner refused, suspension removes rows, listings private, 100k scale. | None. | | Done |

## Measured: search at 100,000 candidates

Three runs through the HTTP API on this machine (login token check, RLS, bounding-box query, scoring, response): **38, 25 and 27 ms.** Target was under 300 ms. This is a local, warm, single-user number, so treat it as an upper-bound sanity check, not a load test. The seeded points are spread over India, so only a few fall inside a 50 km box.

## Notes

*   **Plan deviation:** the plan says approval also rebuilds search rows. Listings require an approved business, so none can exist at approval time; the rebuild would always be empty and is skipped. Relocation and every listing change do rebuild.
*   **Plan deviation:** `GeoCoordinates` is shared by other code, so the India and (0,0) checks live in `india_coordinates()` in the geocoder module, not in the shared class.
*   **Known gap:** there is no suspend endpoint. Suspension is tested by setting the profile status and rebuilding. A suspend action for admins is a natural small follow-up.
*   **Known gap:** a tenant's database role can UPDATE its own `business_profiles.status` under RLS (from Phase 1b). The app never exposes it, but a bug in app code could. Tightening needs a column-level rule or a trigger.
*   **Not done:** listing changes are not written to the audit chain.
*   `InMemoryCounterpartySearch` now also accepts the rebuild, so it stays a test double.
