# Local Loop zones in the brain (2026-12-28)

- Bill asked for the map's zones to connect to Looper's TypeDB. Each public
  `marker_id` is one `zone_marker`, filed in one suburb by the suburb's slug
  (`bondi`, `bondi-beach`, `tamarama`). Never matched by postcode or nearest centre.
- LocalLoop counts the totals and the map reads them there. TypeDB holds a copy,
  so the map keeps working when TypeDB is off.
- An uncounted total has no attribute. Unknown is never stored as 0.
- Looper reads the public list (`brain/sync_zones.py`), so no new secret or sender
  is needed. Totals are aggregates; no member details are read or stored.
