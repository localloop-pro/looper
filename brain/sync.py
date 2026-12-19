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
  • Upserts the business_entity in TypeDB (delete-old-attrs + insert-new).
  • Links it to the nearest suburb via located_in.
  • TypeDB errors are caught and logged; they NEVER propagate.
"""
from __future__ import annotations

import csv
import logging
import math
import os
from functools import lru_cache
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

SUBURBS_CSV = Path(__file__).parent / "data" / "suburbs.csv"
_TYPEDB_ENABLED = os.getenv("TYPEDB_ENABLED", "false").lower() == "true"
_TYPEDB_HOST = os.getenv("TYPEDB_ADDRESS") or "localhost:1729"
_TYPEDB_DB = os.getenv("TYPEDB_DB") or "localloop"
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


# ── TypeDB helpers ────────────────────────────────────────────────────────────


def _tql_escape(value: str) -> str:
    """Escape a string for safe interpolation inside TypeQL double-quoted literals."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _get_driver():
    from typedb.driver import TypeDB  # type: ignore[import]
    return TypeDB.core_driver(_TYPEDB_HOST)


def _concept_value(concept) -> str | bool | int | float | None:
    """Extract primitive value from a TypeDB concept (API-version-agnostic)."""
    try:
        return concept.get_value()
    except AttributeError:
        try:
            return concept.value
        except AttributeError:
            return None


def _business_exists(session, hybrid_card_id: str) -> bool:
    from typedb.driver import TransactionType  # type: ignore[import]
    with session.transaction(TransactionType.READ) as tx:
        results = list(tx.query.get(
            f'match $b isa business_entity, has hybrid_card_id "{hybrid_card_id}"; get $b; limit 1;'
        ))
        return len(results) > 0


def _slugify(name: str) -> str:
    return name.lower().replace(" ", "-").replace("'", "")


def _upsert_business(session, *, hybrid_card_id: str, name: str,
                     category: str, lat: float | None, lng: float | None,
                     is_active: bool, archetype_id: Optional[str],
                     sub_type: Optional[str],
                     slug: Optional[str] = None,
                     skip_archetype: bool = False,
                     tier: str = "premium") -> None:
    """Insert or update a business_entity in TypeDB.

    skip_archetype=True: preserve existing archetype_id/sub_type in TypeDB
    (used by full_sync.py which reads from SQLite and has no archetype data).
    slug: sender-supplied stable slug; falls back to _slugify(name) when absent.
    """
    from typedb.driver import TransactionType  # type: ignore[import]

    # Escape all string values before TypeQL interpolation
    hid_e = _tql_escape(hybrid_card_id)
    name_e = _tql_escape(name)
    # Prefer the sender's authoritative slug; derive from name only when absent.
    slug_e = _tql_escape(slug) if slug else _tql_escape(_slugify(name))
    arch_e = _tql_escape(archetype_id or category or "other")
    sub_e = _tql_escape(sub_type or "")

    with session.transaction(TransactionType.WRITE) as tx:
        if _concept_value is not None and _business_exists(session, hybrid_card_id):
            # Delete mutable core attributes before re-inserting (TypeDB 2.x update pattern).
            # TypeQL 2 ownership deletion binds the attribute variable ($n) and deletes
            # via that variable — repeating the type label ("has name $n") is invalid.
            #
            # slug handling: only delete/re-insert slug when the sender supplied one
            # (card events). Deal events and full_sync pass slug=None — preserving the
            # card-event slug prevents a deal update from clobbering the stable identifier.
            if slug is not None:
                tx.query.delete(
                    f'match $b isa business_entity, has hybrid_card_id "{hid_e}", '
                    f'has name $n, has slug $sl, has is_active $ia; '
                    f'delete $b has $n; $b has $sl; $b has $ia;'
                )
                slug_insert = f'has slug "{slug_e}", '
            else:
                tx.query.delete(
                    f'match $b isa business_entity, has hybrid_card_id "{hid_e}", '
                    f'has name $n, has is_active $ia; '
                    f'delete $b has $n; $b has $ia;'
                )
                slug_insert = ""
            if not skip_archetype:
                tx.query.delete(
                    f'match $b isa business_entity, has hybrid_card_id "{hid_e}", '
                    f'has archetype_id $ai, has sub_type $st; '
                    f'delete $b has $ai; $b has $st;'
                )
            if lat is not None:
                tx.query.delete(
                    f'match $b isa business_entity, has hybrid_card_id "{hid_e}", '
                    f'has latitude $la, has longitude $lo; '
                    f'delete $b has $la; $b has $lo;'
                )
            arch_insert = (
                f'has archetype_id "{arch_e}", has sub_type "{sub_e}", '
                if not skip_archetype else ""
            )
            tx.query.insert(
                f'match $b isa business_entity, has hybrid_card_id "{hid_e}"; '
                f'insert $b has name "{name_e}", '
                + slug_insert
                + arch_insert
                + f'has is_active {str(is_active).lower()}'
                + (f', has latitude {lat}, has longitude {lng}' if lat is not None else '')
                + ';'
            )
        else:
            # New entity — always write archetype (fallback to category for SQLite rows)
            attrs = (
                f'has hybrid_card_id "{hid_e}", '
                f'has name "{name_e}", has slug "{slug_e}", '
                f'has archetype_id "{arch_e}", has sub_type "{sub_e}", '
                f'has tier "{_tql_escape(tier)}", has is_active {str(is_active).lower()}'
            )
            if lat is not None and lng is not None:
                attrs += f', has latitude {lat}, has longitude {lng}'
            tx.query.insert(f'insert $b isa business_entity, {attrs};')
        tx.commit()


def _clear_suburb(session, hybrid_card_id: str) -> None:
    """Remove any located_in relation for a business (stale location or out-of-area move)."""
    from typedb.driver import TransactionType  # type: ignore[import]
    hid_e = _tql_escape(hybrid_card_id)
    with session.transaction(TransactionType.WRITE) as tx:
        tx.query.delete(
            f'match $b isa business_entity, has hybrid_card_id "{hid_e}"; '
            f'$r (contained: $b) isa located_in; '
            f'delete $r isa located_in;'
        )
        tx.commit()


def _link_suburb(session, hybrid_card_id: str, suburb_name: str) -> None:
    """Create a located_in relation from the business_entity to the suburb
    (if one does not already exist)."""
    from typedb.driver import TransactionType  # type: ignore[import]

    # Check if located_in already exists for this business
    with session.transaction(TransactionType.READ) as tx:
        existing = list(tx.query.get(
            f'match $b isa business_entity, has hybrid_card_id "{hybrid_card_id}"; '
            f'$s isa suburb, has name "{suburb_name}"; '
            f'(contained: $b, container: $s) isa located_in; '
            f'get $b; limit 1;'
        ))
    if existing:
        return

    # Remove any stale located_in for this business before adding new one
    with session.transaction(TransactionType.WRITE) as tx:
        tx.query.delete(
            f'match $b isa business_entity, has hybrid_card_id "{hybrid_card_id}"; '
            f'$r (contained: $b) isa located_in; '
            f'delete $r isa located_in;'
        )
        tx.query.insert(
            f'match $b isa business_entity, has hybrid_card_id "{hybrid_card_id}"; '
            f'$s isa suburb, has name "{suburb_name}"; '
            f'insert (contained: $b, container: $s) isa located_in;'
        )
        tx.commit()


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
) -> bool:
    """Upsert one business into TypeDB.  Never raises — TypeDB errors are
    logged and swallowed so the caller (ingest route) always succeeds.

    Returns True on success, False if the sync was skipped or failed.

    slug: sender-supplied stable slug (card payload); falls back to _slugify(name).
    skip_archetype=True: do not overwrite existing archetype_id/sub_type in
    TypeDB (used by full_sync.py which reads SQLite and has no archetype data).
    """
    if not _TYPEDB_ENABLED:
        return True  # disabled is not an error

    try:
        from typedb.driver import SessionType  # type: ignore[import]
    except ImportError:
        logger.debug("typedb-driver not installed; skipping brain sync")
        return False

    suburb = nearest_suburb(lat, lng) if (lat is not None and lng is not None) else None

    try:
        with _get_driver() as driver:
            with driver.session(_TYPEDB_DB, SessionType.DATA) as session:
                _upsert_business(
                    session,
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
                if suburb:
                    _link_suburb(session, hybrid_card_id, suburb)
                elif lat is not None and lng is not None:
                    # Coords given but outside seeded area — remove stale located_in
                    _clear_suburb(session, hybrid_card_id)
        return True
    except Exception as exc:
        # ADDITIVE RULE: TypeDB down ≠ ingest failure.
        logger.warning("TypeDB sync failed for %s: %s", hybrid_card_id, exc)
        return False


# ── LocalLoop map pins (003_community_pin.tql) ───────────────────────────────

def _upsert_pin(session, *, pin_id: str, category: str, title: str,
                lat: float, lng: float, is_active: bool, po_box: Optional[str]) -> None:
    """Insert or update a community_pin (delete mutable attrs + re-insert)."""
    from typedb.driver import TransactionType  # type: ignore[import]
    pid_e = _tql_escape(pin_id)
    with session.transaction(TransactionType.READ) as tx:
        exists = bool(list(tx.query.get(
            f'match $p isa community_pin, has pin_id "{pid_e}"; get $p; limit 1;')))
    attrs = (f'has pin_category "{_tql_escape(category)}", has title "{_tql_escape(title)}", '
             f'has po_box "{_tql_escape(po_box or "")}", has is_active {str(is_active).lower()}, '
             f'has latitude {lat}, has longitude {lng}')
    with session.transaction(TransactionType.WRITE) as tx:
        if exists:
            tx.query.delete(
                f'match $p isa community_pin, has pin_id "{pid_e}", has pin_category $c, '
                f'has title $t, has po_box $pb, has is_active $ia, has latitude $la, has longitude $lo; '
                f'delete $p has $c; $p has $t; $p has $pb; $p has $ia; $p has $la; $p has $lo;')
            tx.query.insert(f'match $p isa community_pin, has pin_id "{pid_e}"; insert $p {attrs};')
        else:
            tx.query.insert(f'insert $p isa community_pin, has pin_id "{pid_e}", {attrs};')
        tx.commit()


def block_slug(po_box: str, suburb_name: str) -> str:
    """Stable id of a PO Box block: the label is only unique inside its suburb."""
    return f"{_slugify(suburb_name)}--{_slugify(po_box.strip())}"


def _ensure_po_box_block(session, po_box: str, suburb_name: str) -> str:
    """Create the block (and file it in its suburb) if it is not there yet.
    Returns the block slug."""
    from typedb.driver import TransactionType  # type: ignore[import]
    slug = block_slug(po_box, suburb_name)
    slug_e = _tql_escape(slug)
    with session.transaction(TransactionType.READ) as tx:
        exists = bool(list(tx.query.get(
            f'match $b isa po_box_block, has slug "{slug_e}"; get $b; limit 1;')))
    if not exists:
        with session.transaction(TransactionType.WRITE) as tx:
            tx.query.insert(
                f'match $s isa suburb, has name "{_tql_escape(suburb_name)}"; '
                f'insert $b isa po_box_block, has name "{_tql_escape(po_box.strip())}", '
                f'has slug "{slug_e}"; (contained: $b, container: $s) isa located_in;')
            tx.commit()
    return slug


def _link_pin_block(session, pin_id: str, suburb_name: str, po_box: Optional[str]) -> None:
    """File the pin in its PO Box block when it names one (the block sits in
    the suburb), otherwise straight in the suburb. One located_in per pin."""
    from typedb.driver import TransactionType  # type: ignore[import]
    pid_e = _tql_escape(pin_id)
    if po_box and po_box.strip():
        container = f'$c isa po_box_block, has slug "{_tql_escape(_ensure_po_box_block(session, po_box, suburb_name))}"; '
    else:
        container = f'$c isa suburb, has name "{_tql_escape(suburb_name)}"; '
    with session.transaction(TransactionType.WRITE) as tx:
        tx.query.delete(
            f'match $p isa community_pin, has pin_id "{pid_e}"; '
            f'$r (contained: $p) isa located_in; delete $r isa located_in;')
        tx.query.insert(
            f'match $p isa community_pin, has pin_id "{pid_e}"; ' + container +
            f'insert (contained: $p, container: $c) isa located_in;')
        tx.commit()


def _link_pin_poster(session, pin_id: str, hybrid_card_id: Optional[str]) -> None:
    """Point the pin at the business that posted it; drop the link when the
    sender no longer names one. A card Looper has not seen yet is skipped
    (the next card.upserted + pin event pair re-links it)."""
    from typedb.driver import TransactionType  # type: ignore[import]
    pid_e = _tql_escape(pin_id)
    poster_known = bool(hybrid_card_id) and _business_exists(session, hybrid_card_id)
    with session.transaction(TransactionType.WRITE) as tx:
        tx.query.delete(
            f'match $p isa community_pin, has pin_id "{pid_e}"; '
            f'$r (post: $p) isa posted_by; delete $r isa posted_by;')
        if poster_known:
            tx.query.insert(
                f'match $p isa community_pin, has pin_id "{pid_e}"; '
                f'$b isa business_entity, has hybrid_card_id "{_tql_escape(hybrid_card_id)}"; '
                f'insert (post: $p, poster: $b) isa posted_by;')
        tx.commit()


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
) -> bool:
    """Upsert one LocalLoop map pin into TypeDB and file it in its block:
    the PO Box block it names (created on first sight, inside its suburb),
    else the suburb itself. Never raises; returns False when skipped or
    failed (same additive rule as sync_business). locality is the suburb the
    poster named; it wins over the nearest suburb centre when it is a seeded
    suburb."""
    if not _TYPEDB_ENABLED:
        return True
    try:
        from typedb.driver import SessionType  # type: ignore[import]
    except ImportError:
        logger.debug("typedb-driver not installed; skipping pin brain sync")
        return False

    suburb = None
    if locality:
        wanted = locality.strip().lower()
        suburb = next((e.name for e in _load_suburbs() if e.name.lower() == wanted), None)
    if suburb is None:
        suburb = nearest_suburb(lat, lng)

    try:
        with _get_driver() as driver:
            with driver.session(_TYPEDB_DB, SessionType.DATA) as session:
                _upsert_pin(session, pin_id=pin_id, category=category, title=title,
                            lat=lat, lng=lng, is_active=is_active, po_box=po_box)
                if suburb:
                    _link_pin_block(session, pin_id, suburb, po_box)
                _link_pin_poster(session, pin_id, hybrid_card_id)
        return True
    except Exception as exc:
        logger.warning("TypeDB pin sync failed for %s: %s", pin_id, exc)
        return False
