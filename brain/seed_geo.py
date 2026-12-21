"""Seed TypeDB with the LOOPER geo hierarchy.

Reads brain/data/suburbs.csv and inserts (idempotently):
  World → Country → State → City / Council → Suburb chain with located_in relations.
  Nearby relations (≤ NEARBY_KM) between all suburb pairs.

Safe to re-run: checks entity existence before inserting.

Usage:
    python brain/seed_geo.py [--host localhost:1729] [--db localloop]

Requires: migrate.py must have been run first.
"""
import argparse
import csv
import math
import os
import sys
from pathlib import Path
from typing import NamedTuple

# Scripts run as `python brain/x.py`, and ingest imports this folder directly:
# make the repo root importable so `brain.*` resolves in every case.
_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.append(_ROOT)

from brain import places  # noqa: E402
from brain.client import open_driver, query_rows, tql  # noqa: E402

DATA_FILE = Path(__file__).parent / "data" / "suburbs.csv"
DEFAULT_HOST = os.getenv("TYPEDB_ADDRESS") or "localhost:1729"
DEFAULT_DB = os.getenv("TYPEDB_DB") or "localloop"
NEARBY_KM = 10.0


class SuburbRow(NamedTuple):
    name: str
    postcode: str
    lat: float
    lng: float
    city: str
    state: str
    country: str


def haversine(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in km."""
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (math.sin(dlat / 2) ** 2
         + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2))
         * math.sin(dlng / 2) ** 2)
    return R * 2 * math.asin(math.sqrt(min(a, 1.0)))


def _slugify(name: str) -> str:
    return name.lower().replace(" ", "-").replace("'", "")


def _load_csv() -> list[SuburbRow]:
    rows: list[SuburbRow] = []
    with DATA_FILE.open() as fh:
        for r in csv.DictReader(fh):
            rows.append(SuburbRow(
                name=r["name"].strip(),
                postcode=r["postcode"].strip(),
                lat=float(r["lat"]),
                lng=float(r["lng"]),
                city=r["parent_city"].strip(),
                state=r["parent_state"].strip(),
                country=r["parent_country"].strip(),
            ))
    return rows


def _names(tx, entity_type: str) -> set[str]:
    """The names already stored for this type."""
    return {name for (name,) in query_rows(
        tx, f"match $x isa {entity_type}, has name $n;", "n")}


def seed(host: str, db_name: str) -> None:
    try:
        from typedb.driver import TransactionType  # type: ignore[import]
    except ImportError:
        print("ERROR: typedb-driver not installed. "
              "Run: pip install -r requirements-brain.txt", file=sys.stderr)
        sys.exit(1)

    rows = _load_csv()
    print(f"Loaded {len(rows)} rows from {DATA_FILE}")

    with open_driver(host) as driver:
        # ── Step 1: geo entity chain ─────────────────────────────────────────
        inserts_made = 0
        with driver.transaction(db_name, TransactionType.WRITE) as tx:
            existing = {kind: _names(tx, kind)
                        for kind in ("world", *places.LEVELS)}

            def add(kind: str, name: str, attrs: str = ""):
                nonlocal inserts_made
                if name in existing[kind]:
                    return
                tx.query(f"insert $x isa {kind}, has name {tql(name)}, "
                         f"has slug {tql(_slugify(name))}{attrs};").resolve()
                existing[kind].add(name)
                inserts_made += 1

            add("world", "Earth")
            for row in rows:
                point = f", has latitude {row.lat}, has longitude {row.lng}"
                add("country", row.country,
                    ', has country_code "AU", has latitude -25.0, has longitude 133.0')
                add("city", row.city, point)
                add("suburb", row.name, f", has postcode {tql(row.postcode)}{point}")
            for kind, name in places.parents():  # councils and states
                add(kind, name)

            links = {(block, up) for block, ups in places.parents().items() for up in ups}
            links |= {(block, ("world", "Earth"))
                      for block in places.parents() if block[0] == "country"}
            linked = {((ka, a), (kb, b)) for ka, a, kb, b in query_rows(
                tx, "match located_in (contained: $a, container: $b); "
                    "$a isa! $ka, has name $na; $b isa! $kb, has name $nb; "
                    "$a isa geo_region;", "ka", "na", "kb", "nb")}
            for (kind, name), (up_kind, up_name) in sorted(links - linked):
                tx.query(f"match $x isa {kind}, has name {tql(name)}; "
                         f"$p isa {up_kind}, has name {tql(up_name)}; "
                         f"insert located_in (contained: $x, container: $p);").resolve()
                inserts_made += 1
            tx.commit()
        print(f"  geo chain: {inserts_made} inserts (0 if all existed)")

        # ── Step 2: nearby relations ─────────────────────────────────────────
        # Insert both (a→b) and (b→a) so TypeQL can find neighbors from
        # either endpoint with role-specific queries like (region-a: $x).
        nearby_inserts = 0
        with driver.transaction(db_name, TransactionType.WRITE) as tx:
            existing_pairs = set(query_rows(
                tx, "match nearby (region-a: $a, region-b: $b); "
                    "$a has name $na; $b has name $nb;", "na", "nb"))
            for i, a in enumerate(rows):
                for b in rows[i + 1:]:
                    dist = haversine(a.lat, a.lng, b.lat, b.lng)
                    if dist > NEARBY_KM:
                        continue
                    for x, y in [(a, b), (b, a)]:
                        if (x.name, y.name) in existing_pairs:
                            continue
                        tx.query(
                            f"match $a isa suburb, has name {tql(x.name)}; "
                            f"$b isa suburb, has name {tql(y.name)}; "
                            f"insert $n isa nearby, links (region-a: $a, region-b: $b), "
                            f"has distance_km {round(dist, 2)};").resolve()
                        existing_pairs.add((x.name, y.name))
                        nearby_inserts += 1
            tx.commit()
        print(f"  nearby: {nearby_inserts} directed pairs inserted (≤ {NEARBY_KM} km)")

    print("Geo seed complete.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="LOOPER TypeDB geo seeder")
    p.add_argument("--host", default=DEFAULT_HOST)
    p.add_argument("--db", default=DEFAULT_DB)
    args = p.parse_args()
    seed(args.host, args.db)
