"""Local Loop zones → TypeDB: link each map marker to its suburb, with its totals.

Reads the public zone list the map and Supa-admin use (GET /api/zones/clusters:
aggregate totals only, no member details) and writes one zone_marker per
published zone. Read-only towards LocalLoop. Safe to re-run.

Usage:
    python brain/sync_zones.py --dry-run     # show what would be written
    python brain/sync_zones.py               # needs migrate.py and seed_geo.py first

Environment:
    LOCALLOOP_ZONES_URL   default https://localloop.ai/api/zones/clusters
    TYPEDB_*              see client.py
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brain.client import database_from_env, open_driver, query_rows, tql  # noqa: E402
from brain.sync import _load_suburbs, _slugify  # noqa: E402

DEFAULT_URL = "https://localloop.ai/api/zones/clusters"
# The map's name for each total → the graph's.
TOTALS = {"members": "member_total", "services": "service_total",
          "deals": "offer_total", "activities": "activity_total"}


def fetch(url: str) -> dict:
    if not url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        raise ValueError("the zone list must be read over https")
    request = urllib.request.Request(url, headers={"Accept": "application/json",
                                                   "User-Agent": "looper-zone-sync"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def parse(body: dict) -> list[dict]:
    """The zones in the list. A total is kept only when the platform's database
    counted it; anything else is None (unknown), never 0."""
    if not isinstance(body, dict) or not isinstance(body.get("zones"), list):
        raise ValueError("unexpected zone list")
    places = {_slugify(entry.name) for entry in _load_suburbs()}
    zones = []
    for row in body["zones"]:
        marker_id, name = str(row.get("marker_id") or "").strip(), str(row.get("name") or "").strip()
        if not marker_id or not name or not _number(row.get("lat")) or not _number(row.get("lng")):
            raise ValueError("a zone in the list has no id, name or position")
        counted = row.get("totals") if row.get("stats_source") == "database" else None
        counted = counted if isinstance(counted, dict) else {}
        zones.append({
            "marker_id": marker_id, "name": name, "postcode": str(row.get("postcode") or ""),
            "lat": float(row["lat"]), "lng": float(row["lng"]), "is_active": row.get("live") is not False,
            # The suburb's slug in the graph, from the exact name only. A postcode or the
            # nearest centre would mix up Bondi, Bondi Beach and Tamarama.
            "place": _slugify(name) if _slugify(name) in places else None,
            "totals": {ours: counted[theirs] if type(counted.get(theirs)) is int and counted[theirs] >= 0 else None
                       for theirs, ours in TOTALS.items()},
        })
    return zones


def _zone(marker_id: str) -> str:
    return f"match $z isa zone_marker, has marker_id {tql(marker_id)};"


def write_zone(tx, zone: dict, read_at: str) -> None:
    """Insert or update one marker in place and file it in its suburb."""
    match = _zone(zone["marker_id"])
    if not query_rows(tx, f"{match} $z has marker_id $id;", "id"):
        tx.query(f"insert $z isa zone_marker, has marker_id {tql(zone['marker_id'])};").resolve()
    attrs = [f"has name {tql(zone['name'])}", f"has postcode {tql(zone['postcode'])}",
             f"has latitude {zone['lat']}", f"has longitude {zone['lng']}",
             f"has is_active {str(zone['is_active']).lower()}", f"has zone_read_at {tql(read_at)}"]
    for name, total in zone["totals"].items():
        if total is None:  # it was known before and is not now
            tx.query(f"{match} $z has {name} $old; delete has $old of $z;").resolve()
        else:
            attrs.append(f"has {name} {total}")
    tx.query(f"{match} update {' '.join(f'$z {attr};' for attr in attrs)}").resolve()
    tx.query(f"{match} $r isa located_in, links (contained: $z); delete $r;").resolve()
    if zone["place"]:
        tx.query(f"{match} $s isa suburb, has slug {tql(zone['place'])}; "
                 f"insert located_in (contained: $z, container: $s);").resolve()


def retire_missing(tx, marker_ids: set[str]) -> int:
    """A marker the owner removed from the map is kept but switched off."""
    gone = [mid for (mid,) in query_rows(
        tx, "match $z isa zone_marker, has marker_id $id, has is_active true;", "id")
        if mid not in marker_ids]
    for marker_id in gone:
        tx.query(f"{_zone(marker_id)} update $z has is_active false;").resolve()
    return len(gone)


def sync(zones: list[dict]) -> int:
    """Write every zone in one transaction. Returns how many markers were retired."""
    from typedb.driver import TransactionType  # type: ignore[import]
    if not zones:
        raise ValueError("the zone list is empty; nothing was changed")
    read_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open_driver() as driver:
        with driver.transaction(database_from_env(), TransactionType.WRITE) as tx:
            for zone in zones:
                write_zone(tx, zone, read_at)
            retired = retire_missing(tx, {zone["marker_id"] for zone in zones})
            tx.commit()
    return retired


def main() -> int:
    parser = argparse.ArgumentParser(description="Local Loop zones → TypeDB")
    parser.add_argument("--url", default=os.getenv("LOCALLOOP_ZONES_URL") or DEFAULT_URL)
    parser.add_argument("--dry-run", action="store_true", help="show the zones without writing")
    args = parser.parse_args()
    zones = parse(fetch(args.url))
    for zone in zones:
        totals = ", ".join(f"{name.removesuffix('_total')} {'unknown' if total is None else total}"
                           for name, total in zone["totals"].items())
        print(f"{zone['name']} {zone['postcode']} -> {zone['place'] or 'NO MATCHING PLACE'}: {totals}")
    if args.dry_run:
        print("Dry run: nothing was written.")
        return 0
    retired = sync(zones)
    print(f"Wrote {len(zones)} zones, switched off {retired}.")
    return 0 if all(zone["place"] for zone in zones) else 1


if __name__ == "__main__":
    sys.exit(main())
