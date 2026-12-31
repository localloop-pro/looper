# Stored is not shown (2027-01-01)

Looper saved every HybridCard deal it received, but `/api/search` only read the
card link from that table, so Looper never mentioned an offer. When a receiver
is added, check that something a visitor sees also reads the table.
