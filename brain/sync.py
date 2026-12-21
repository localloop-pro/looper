"""F2.2 — TypeDB sync worker.

Called from backend/routes/ingest.py as a FastAPI BackgroundTask after every
successful bridge ingest.  TypeDB being unreachable or TYPEDB_ENABLED=false
never blocks ingest — this is additive (TYPEDB-GEO-HIERARCHY-SPEC §4).

Public API (used by ingest.py and full_sync.py):
    sync_business(hybrid_card_id, name, category, lat, lng, is_active,
                  archetype_id=None, sub_type=None)
    sync_pin(pin_id, category, title, lat, lng, is_active,
             hybrid_card_id=None, po_box=None, locality=None)

Internally:
  • Finds the nearest suburb by haversine over brain/data/suburbs.csv.
  • Upserts the business_entity in TypeDB.
  • Links it to the nearest suburb (located_in) and its category (in_category).
  • TypeDB errors are caught and logged; they NEVER propagate.
"""
from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import quote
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


# ── LocalLoop map pins (004_community_pin.tql) ───────────────────────────────

def block_slug(po_box: str, suburb_name: str) -> str:
    """Stable id of a PO Box block: the label is only unique inside its suburb.
    Labels that differ in any character ("BB 12", "BB-12") stay separate blocks."""
    label = quote(" ".join(po_box.split()).lower(), safe="-")
    return f"{_slugify(suburb_name)}--{label}"


def _pin(pin_id: str) -> str:
    return f"match $p isa community_pin, has pin_id {tql(pin_id)};"


def pin_stamp(value) -> str:
    """The map's updated_at as one comparable string (UTC, microseconds).
    Accepts a datetime or the text SQLite stores; "" when there is none."""
    if not value:
        return ""
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.isoformat(timespec="microseconds")


def _graph_is_newer(tx, pin_id: str, stamp: str) -> bool:
    """True when the graph already holds a later state of this pin."""
    held = query_rows(tx, f"{_pin(pin_id)} $p has pin_updated_at $u;", "u")
    # A state with no clock (an old row) never replaces one that has a clock.
    return bool(held and (not stamp or held[0][0] > stamp))


def _upsert_pin(tx, *, pin_id: str, category: str, title: str,
                lat: float, lng: float, is_active: bool, po_box: Optional[str],
                stamp: str = "") -> None:
    """Insert or update a community_pin in place."""
    if not query_rows(tx, f"{_pin(pin_id)} $p has pin_id $id;", "id"):
        tx.query(f"insert $p isa community_pin, has pin_id {tql(pin_id)};").resolve()
    attrs = [f"has pin_category {tql(category)}", f"has title {tql(title)}",
             f"has po_box {tql((po_box or '').strip())}",
             f"has is_active {str(is_active).lower()}",
             f"has latitude {float(lat)}", f"has longitude {float(lng)}"]
    if stamp:
        attrs.append(f"has pin_updated_at {tql(stamp)}")
    tx.query(f"{_pin(pin_id)} update {' '.join(f'$p {attr};' for attr in attrs)}").resolve()


def _ensure_po_box_block(tx, po_box: str, suburb_name: str) -> str:
    """Create the block inside its suburb if it is not there yet; returns its slug.
    A suburb the graph does not hold creates nothing."""
    slug = block_slug(po_box, suburb_name)
    if not query_rows(tx, f"match $b isa po_box_block, has slug {tql(slug)}; "
                          f"$b has slug $s;", "s"):
        tx.query(
            f"match $s isa suburb, has name {tql(suburb_name)}; "
            f"insert $b isa po_box_block, has name {tql(po_box.strip())}, "
            f"has slug {tql(slug)}; located_in (contained: $b, container: $s);").resolve()
    return slug


def _link_pin_block(tx, pin_id: str, suburb_name: Optional[str],
                    po_box: Optional[str]) -> None:
    """File the pin in the PO Box block it names (which sits in the suburb), else
    straight in the suburb. One located_in per pin; none outside the seeded area."""
    tx.query(f"{_pin(pin_id)} $r isa located_in, links (contained: $p); "
             f"delete $r;").resolve()
    if not suburb_name:
        return
    if po_box and po_box.strip():
        slug = _ensure_po_box_block(tx, po_box, suburb_name)
        container = f"$c isa po_box_block, has slug {tql(slug)};"
    else:
        container = f"$c isa suburb, has name {tql(suburb_name)};"
    tx.query(f"{_pin(pin_id)} {container} "
             f"insert located_in (contained: $p, container: $c);").resolve()


def _link_pin_poster(tx, pin_id: str, hybrid_card_id: Optional[str]) -> None:
    """Link the pin to the business that posted it, when the graph holds that
    business. A pin from someone else has no posted_by."""
    tx.query(f"{_pin(pin_id)} $r isa posted_by, links (post: $p); delete $r;").resolve()
    if hybrid_card_id:
        tx.query(
            f"{_pin(pin_id)} "
            f"$b isa business_entity, has hybrid_card_id {tql(hybrid_card_id)}; "
            f"insert posted_by (post: $p, poster: $b);").resolve()


def sync_pin(
    pin_id: str,
    category: str,
    title: str,
    lat: float,
    lng: float,
    is_active: bool,
    *,
    hybrid_card_id: Optional[str] = None,
    po_box: Optional[str] = None,
    locality: Optional[str] = None,
    updated_at=None,
) -> bool:
    """Upsert one LocalLoop map pin into TypeDB and file it in its block:
    the PO Box block it names (created on first sight, inside its suburb),
    else the suburb itself. Never raises; returns False when skipped or
    failed (same additive rule as sync_business). locality is the suburb the
    poster named (see suburb_for). updated_at is the map's clock for this
    state: a state older than the one the graph holds is left unwritten, so
    a slow writer (a late task, the nightly sync) cannot undo a newer one."""
    if not _TYPEDB_ENABLED:
        return True
    try:
        from typedb.driver import TransactionType  # type: ignore[import]
    except ImportError:
        logger.debug("typedb-driver not installed; skipping pin brain sync")
        return False

    suburb = suburb_for(locality, lat, lng)

    try:
        with _get_driver() as driver:
            # One transaction: a pin is never left half filed.
            with driver.transaction(_TYPEDB_DB, TransactionType.WRITE) as tx:
                stamp = pin_stamp(updated_at)
                if _graph_is_newer(tx, pin_id, stamp):
                    return True
                _upsert_pin(tx, pin_id=pin_id, category=category, title=title,
                            lat=lat, lng=lng, is_active=is_active, po_box=po_box,
                            stamp=stamp)
                _link_pin_block(tx, pin_id, suburb, po_box)
                _link_pin_poster(tx, pin_id, hybrid_card_id)
                tx.commit()
        return True
    except Exception as exc:
        logger.warning("TypeDB pin sync failed for %s: %s", pin_id, exc)
        return False
