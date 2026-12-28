# 273 — Listing receiver stores HybridCard jobs, rentals and gift cards (2026-12-28)

- looper#273 item 1: `POST /api/ingest/hybridcard-listing` follows the deal and
  card receivers (same HMAC, 64 KB cap, eventId replay, `updated_at` ordering,
  `active:false` deactivates, never deletes). New table `hybridcard_listings`.
- `rank_boost:true` is refused with 422. Unknown fields are dropped, and the
  ledger keeps only the known fields, so stray personal data is not stored.
- Identity: `listing_id` when sent. Otherwise card + kind + title + category,
  compared exactly, because the sender withdraws a renamed job by its old title
  and category. The first event with an id takes over the older row,
  and `pre_id_key` keeps its old identity, so a late event without an id cannot
  reopen a listing that was closed by id.
- Known limits until HybridCard changes: two listings with the same card, kind,
  title and category share one row; rentals never send `active:false`; an
  unpublished card sends no listing events, so any future reader must also check
  that the card's business is active.
- Before `LISTING_BRIDGE_PUSH=true`: add `listing_id` and the rental
  update/close/delete events in hybridcard-v2.
- Open for the owner: listings are stored, not searchable. Showing them in
  `/api/search` is a separate decision (anti-bias rule).

Check it locally: `cd backend && .venv/bin/python -m pytest -q tests/test_ingest_listing.py`.
On a server, the signed `GET /api/ingest/status` shows `counts.active_listings`.
