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
- In TypeDB 3.11.5, `$t is $s` inside an `or` fails with planner error QPL1.
  Compare names instead.
