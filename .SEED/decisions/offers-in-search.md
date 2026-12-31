# Looper shows a card's public offers (2027-01-01)

- Bill asked for Looper to show the public offers from the HybridCard. This
  settles the open question in `273-listing-receiver.md`.
- `/api/search` results carry `offers[]`: active deals, gift cards and jobs
  (`backend/services/card_offers.py`).
- "Any deals?" and "any jobs?" now find the cards that have one. That makes a
  business eligible only; order is still relevance, reviews, distance.
- "Pizza deals" does not pull in every deal nearby: a named thing still decides.
- Rentals stay hidden, because HybridCard never tells us when one closes.
- What HybridCard sends today: deals. Jobs wait for `LISTING_BRIDGE_PUSH=true`
  there, and it has no code that sends gift cards or shop items yet.
