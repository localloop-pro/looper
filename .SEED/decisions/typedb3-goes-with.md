# TypeDB 3 and "what goes with this?"

- The owner's cloud brain is TypeDB 3.12.1, so `brain/` targets TypeDB 3 only.
  No production TypeDB 2 data existed to migrate.
- The driver must match the server's minor version. A 3.12.1 driver crashed the
  connection to a 3.11.5 server, so upgrade both together.
- Remote connections need a password and use TLS unless `TYPEDB_TLS=false`.
- `GET /api/related` is the first feature that uses the graph's links. The pairs
  are kinds of place (`brain/data/goes_with.csv`), never named businesses.
  Ranking stays reviews, recency, proximity.
- SQLite applies the same rule as a fallback, so both engines agree. The graph
  is worth running once it holds links SQLite does not (franchises, service
  areas); until then `TYPEDB_ENABLED` stays `false`.
- `GET /api/within` answers from any block (suburb < council < city < state <
  country), widening outward until something is found. Only direct
  `located_in` links are stored. The rest comes from a recursive query-level
  function (`with fun`), recursing on its own argument first as TypeDB's
  optimisation guide recommends.
- Ask Looper uses the same rule through `GET /api/search?ask=<own words>`. The
  voice router's `q` has the place removed and the thing broadened ("bakeries" →
  "café restaurant food"), so it cannot say what was asked or where. `ask` is
  opt-in, is part of the cache key, and is never logged.
- Paddington, Rose Bay and Vaucluse are each listed in two councils. A business
  there is found under both: we know its suburb, not its side of the boundary.
- A business with no stated suburb counts as inside a suburb only within 3 km of
  its centre, so a far-off business is never claimed for a council we list.
- In TypeDB 3.11.5, `$t is $s` inside an `or` fails with planner error QPL1.
  Compare names instead.
