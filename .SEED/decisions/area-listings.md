# Looper answers from exactly the block that was named (2026-12-29)

Bill asked for each Local Loop block to have its own listings and for Looper to
look after them.

- When the person's words name one suburb, `/api/search` returns the map posts of
  exactly that suburb. The map position and radius no longer decide, and a Bondi
  Beach post never answers for Bondi. The map uses the same boundary rule.
- "What's on in Bondi?" returns everything active there.
- The answer links that suburb's public listings page. Additive fields only:
  `area` and `listings_url`.
- Looper reads. It never publishes, hides or edits a listing.

Posts reach Looper through the map pin feed (localloop.pro-main#993). Until that is
on, the link still works but `pins` stays empty.
