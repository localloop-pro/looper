# looper#273 — An "upsert" event without an id still has an identity

- looper#273: `buildListingPayload` has no listing id. Read what the sender
  does on edit before choosing a key: `updateJob` sends `active:false` for the
  old title and category, then `active:true` for the new ones. That pair is the
  only identity that keeps a rename from leaving the old job active.
- Store an inactive row when a removal arrives for an unknown listing. If the
  removal is only logged, a delayed older upsert brings the closed listing back.
- `extra="ignore"` cleans the table, not the ledger: the raw body still goes
  into `bridge_events.payload`. Write the validated fields there instead.
