"""F2.2 — TypeDB sync worker.

Called from backend/routes/ingest.py as a FastAPI BackgroundTask after every
successful bridge ingest.  TypeDB being unreachable or TYPEDB_ENABLED=false
never blocks ingest — this is additive (TYPEDB-GEO-HIERARCHY-SPEC §4).

Public API (used by ingest.py and full_sync.py):
    sync_business(hybrid_card_id, name, category, lat, lng, is_active,
                  archetype_id=None, sub_type=None)

Internally:
  • Finds the nearest suburb by haversine over brain/data/suburbs.csv.
  • Upserts the business_entity in TypeDB.
  • Links it to the nearest suburb (located_in) and its category (in_category).
  • TypeDB errors are caught and logged; they NEVER propagate.
"""
from __future__ import annotations

import csv
import logging
import math
import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Optional

# Scripts run as `python brain/x.py`, and ingest imports this folder directly:
# make the repo root importable so `brain.*` resolves in every case.
_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.append(_ROOT)

from brain import places  # noqa: E402
from brain.categories import category_key  # noqa: E402
from brain.client import open_driver, query_rows, tql  # noqa: E402

logger = logging.getLogger(__name__)

SUBURBS_CSV = Path(__file__).parent / "data" / "suburbs.csv"
_TYPEDB_ENABLED = os.getenv("TYPEDB_ENABLED", "false").lower() == "true"
_TYPEDB_HOST = os.getenv("TYPEDB_ADDRESS") or "localhost:1729"
_TYPEDB_DB = os.getenv("TYPEDB_DB") or "localloop"
_STATED_SUBURB_KM = 10.0  # trust a stated suburb only this close to its centre
_INSIDE_SUBURB_KM = 3.0   # no stated suburb: this close to a centre counts as inside
_MAX_SUBURB_KM = 100.0  # skip sync for businesses more than 100 km from any seeded suburb


# ── Suburb lookup (haversine nearest) ────────────────────────────────────────

class _SuburbEntry:
    __slots__ = ("name", "lat", "lng")

    def __init__(self, name: str, lat: float, lng: float):
        self.name = name
        self.lat = lat
        self.lng = lng


@lru_cache(maxsize=1)
def _load_suburbs() -> list[_SuburbEntry]:
    entries: list[_SuburbEntry] = []
    try:
        with SUBURBS_CSV.open() as fh:
            for row in csv.DictReader(fh):
                try:
                    entries.append(_SuburbEntry(
                        name=row["name"].strip(),
                        lat=float(row["lat"]),
                        lng=float(row["lng"]),
                    ))
                except (KeyError, ValueError):
                    pass
    except FileNotFoundError:
        logger.warning("brain/data/suburbs.csv not found — nearest-suburb lookup disabled")
    return entries


def _haversine(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (math.sin(dlat / 2) ** 2
         + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2))
         * math.sin(dlng / 2) ** 2)
    return R * 2 * math.asin(math.sqrt(min(a, 1.0)))


def nearest_suburb(lat: float, lng: float) -> Optional[str]:
    """Return the name of the nearest suburb from suburbs.csv, or None.

    Returns None if the nearest suburb is more than _MAX_SUBURB_KM away —
    prevents overseas / interstate businesses being assigned to a Sydney suburb.
    """
    suburbs = _load_suburbs()
    if not suburbs:
        return None
    best = min(suburbs, key=lambda s: _haversine(lat, lng, s.lat, s.lng))
    if _haversine(lat, lng, best.lat, best.lng) > _MAX_SUBURB_KM:
        return None
    return best.name


def suburb_for(stated: Optional[str], lat: Optional[float],
               lng: Optional[float]) -> Optional[str]:
    """The seeded suburb a business belongs to.

    Its own stated suburb wins when we know it (Bondi and Bondi Beach centres
    are 80 m apart, so nearest-centre alone mixes them up), unless its
    coordinates are far away: there is a Paddington in Brisbane too.
    """
    located = lat is not None and lng is not None
    block = places.find(stated)
    if block and block[0] == "suburb":
        entry = next((s for s in _load_suburbs() if s.name == block[1]), None)
        if entry and (not located
                      or _haversine(lat, lng, entry.lat, entry.lng) <= _STATED_SUBURB_KM):
            return entry.name
    return nearest_suburb(lat, lng) if located else None


def certain_suburb(stated: Optional[str], lat: Optional[float],
                   lng: Optional[float]) -> Optional[str]:
    """suburb_for(), or None when the business is too far from that suburb's
    centre to say it is *in* it (suburb_for also files far-off businesses under
    the nearest suburb we know)."""
    name = suburb_for(stated, lat, lng)
    if name is None or lat is None or lng is None:
        return name
    block = places.find(stated)
    reach = _STATED_SUBURB_KM if block == ("suburb", name) else _INSIDE_SUBURB_KM
    entry = next(s for s in _load_suburbs() if s.name == name)
    return name if _haversine(lat, lng, entry.lat, entry.lng) <= reach else None


# ── TypeDB helpers ────────────────────────────────────────────────────────────


def _get_driver():
    return open_driver(_TYPEDB_HOST)


def _slugify(name: str) -> str:
    return name.lower().replace(" ", "-").replace("'", "")


def _upsert_business(tx, *, hybrid_card_id: str, name: str,
                     category: str, lat: float | None, lng: float | None,
                     is_active: bool, archetype_id: Optional[str],
                     sub_type: Optional[str],
                     slug: Optional[str] = None,
                     skip_archetype: bool = False,
                     tier: str = "premium") -> None:
    """Insert or update a business_entity in TypeDB.

    skip_archetype=True: preserve existing archetype_id/sub_type in TypeDB
    (used by full_sync.py which reads from SQLite and has no archetype data).
    slug: sender-supplied stable slug. Deal events and full_sync pass None, so a
    deal can never overwrite the slug a card event set; a new business gets
    _slugify(name).
    """
    match = f"match $b isa business_entity, has hybrid_card_id {tql(hybrid_card_id)};"
    is_new = not query_rows(tx, f"{match} $b has hybrid_card_id $id;", "id")

    attrs = [f"has name {tql(name)}", f"has is_active {str(is_active).lower()}"]
    if slug or is_new:
        attrs.append(f"has slug {tql(slug or _slugify(name))}")
    if is_new:
        attrs.append(f"has tier {tql(tier)}")
    if is_new or not skip_archetype:
        attrs.append(f"has archetype_id {tql(archetype_id or category or 'other')}")
        attrs.append(f"has sub_type {tql(sub_type or '')}")
    if lat is not None and lng is not None:
        attrs += [f"has latitude {float(lat)}", f"has longitude {float(lng)}"]

    if is_new:
        tx.query(f"insert $b isa business_entity, "
                 f"has hybrid_card_id {tql(hybrid_card_id)};").resolve()
    updates = " ".join(f"$b {attr};" for attr in attrs)
    tx.query(f"{match} update {updates}").resolve()


def _clear_suburb(tx, hybrid_card_id: str) -> None:
    """Remove any located_in relation for a business (stale location or out-of-area move)."""
    tx.query(
        f"match $b isa business_entity, has hybrid_card_id {tql(hybrid_card_id)}; "
        f"$r isa located_in, links (contained: $b); delete $r;").resolve()


def _link_suburb(tx, hybrid_card_id: str, suburb_name: str) -> None:
    """Make suburb_name the only suburb this business is located_in."""
    _clear_suburb(tx, hybrid_card_id)
    tx.query(
        f"match $b isa business_entity, has hybrid_card_id {tql(hybrid_card_id)}; "
        f"$s isa suburb, has name {tql(suburb_name)}; "
        f"insert located_in (contained: $b, container: $s);").resolve()


def _link_category(tx, hybrid_card_id: str, category: str) -> None:
    """Make category the only category this business is in_category."""
    tx.query(
        f"match $b isa business_entity, has hybrid_card_id {tql(hybrid_card_id)}; "
        f"$r isa in_category, links (member: $b); delete $r;").resolve()
    key = category_key(category)
    if not key:
        return
    tx.query(f"put $c isa business_category, has category_name {tql(key)};").resolve()
    tx.query(
        f"match $b isa business_entity, has hybrid_card_id {tql(hybrid_card_id)}; "
        f"$c isa business_category, has category_name {tql(key)}; "
        f"insert in_category (member: $b, category: $c);").resolve()


# ── Public API ────────────────────────────────────────────────────────────────

def sync_business(
    hybrid_card_id: str,
    name: str,
    category: str,
    lat: Optional[float],
    lng: Optional[float],
    is_active: bool,
    *,
    archetype_id: Optional[str] = None,
    sub_type: Optional[str] = None,
    slug: Optional[str] = None,
    skip_archetype: bool = False,
    tier: str = "premium",
    suburb: Optional[str] = None,
) -> bool:
    """Upsert one business into TypeDB.  Never raises — TypeDB errors are
    logged and swallowed so the caller (ingest route) always succeeds.

    Returns True on success, False if the sync was skipped or failed.

    suburb: the suburb the business states, if any (see suburb_for).
    slug: sender-supplied stable slug (card payload); falls back to _slugify(name).
    skip_archetype=True: do not overwrite existing archetype_id/sub_type in
    TypeDB (used by full_sync.py which reads SQLite and has no archetype data).
    """
    if not _TYPEDB_ENABLED:
        return True  # disabled is not an error

    try:
        from typedb.driver import TransactionType  # type: ignore[import]
    except ImportError:
        logger.debug("typedb-driver not installed; skipping brain sync")
        return False

    suburb = suburb_for(suburb, lat, lng)

    try:
        with _get_driver() as driver:
            # One transaction: a business is never left half updated.
            with driver.transaction(_TYPEDB_DB, TransactionType.WRITE) as tx:
                _upsert_business(
                    tx,
                    hybrid_card_id=hybrid_card_id,
                    name=name,
                    category=category,
                    lat=lat,
                    lng=lng,
                    is_active=is_active,
                    archetype_id=archetype_id,
                    sub_type=sub_type,
                    slug=slug,
                    skip_archetype=skip_archetype,
                    tier=tier,
                )
                _link_category(tx, hybrid_card_id, category)
                if suburb:
                    _link_suburb(tx, hybrid_card_id, suburb)
                elif lat is not None and lng is not None:
                    # Coords given but outside seeded area — remove stale located_in
                    _clear_suburb(tx, hybrid_card_id)
                tx.commit()
        return True
    except Exception as exc:
        # ADDITIVE RULE: TypeDB down ≠ ingest failure.
        logger.warning("TypeDB sync failed for %s: %s", hybrid_card_id, exc)
        return False
