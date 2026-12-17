"""LOOPER API — GET /api/related: "what else nearby goes with this?"

From one business, suggests other KINDS of place that suit it (a café → a
bakery, a gym) in the same or neighbouring suburbs. The pairs of kinds live in
brain/data/goes_with.csv.

TypeDB answers when TYPEDB_ENABLED=true; on any problem SQLite answers with the
same rule and the same response shape ("engine": "fallback").

ANTI-BIAS INVARIANT (BRIDGE-CONTRACT-v1 §7): a pair only says which kinds of
place suit each other. Order is review count, review recency, then proximity —
never discount, source, tier, or any paid signal.
"""
import logging
import math
import os

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

from models import Business, get_db
from routes.discover import _SUBURB_BUFFER_KM, _graph_failure_summary
from routes.search import (_NO_REVIEWS, card_urls, haversine_km,
                           review_stats, top_reviews)
from schemas import SearchResult
from services.graph import categories, graph

router = APIRouter(prefix="/api", tags=["discover"])
logger = logging.getLogger("looper.related")

_SEED_PREFIX = "seed:"  # brain/full_sync.py's graph id for a business with no card


def _graph_id(biz: Business) -> str:
    return biz.hybrid_card_id or f"{_SEED_PREFIX}{biz.id}"


def businesses_for(db: Session, graph_ids: set[str]) -> list[Business]:
    """The SQLite rows behind a set of graph ids."""
    seed_ids = [int(i.removeprefix(_SEED_PREFIX)) for i in graph_ids
                if i.startswith(_SEED_PREFIX) and i.removeprefix(_SEED_PREFIX).isdigit()]
    card_ids = [i for i in graph_ids if not i.startswith(_SEED_PREFIX)]
    return db.query(Business).filter(
        Business.id.in_(seed_ids) | Business.hybrid_card_id.in_(card_ids)).all()


def ranked_results(db: Session, found: list[tuple[Business, float | None]],
                   limit: int) -> list[SearchResult]:
    """Review count, then review recency, then proximity. Nothing else."""
    stats = review_stats(db, [biz.id for biz, _ in found])

    def rank(item):
        biz, distance = item
        count, _, latest = stats.get(biz.id, _NO_REVIEWS)
        return (-count, -(latest.timestamp() if latest else 0),
                math.inf if distance is None else distance, biz.id)

    page = sorted(found, key=rank)[:limit]
    businesses = [biz for biz, _ in page]
    tops = top_reviews(db, [biz.id for biz in businesses])
    urls = card_urls(db, businesses)
    results = []
    for biz, distance in page:
        count, rating, _ = stats.get(biz.id, _NO_REVIEWS)
        results.append(SearchResult(
            business_id=biz.id, name=biz.name, category=biz.category,
            address=biz.address, lat=biz.lat, lng=biz.lng,
            review_count=count,
            avg_rating=round(rating, 1) if rating else None,
            top_review=tops.get(biz.id),
            distance_km=None if distance is None else round(distance, 1),
            website=biz.website,
            card_url=urls.get(biz.id),
        ))
    return results


def _graph_candidates(db: Session, source: Business, radius_km: float) -> list[Business]:
    """Follow business → category → goes_with → category → business in TypeDB.

    Raises if TypeDB fails or does not know this business yet.
    """
    start = (
        f"match $b isa business_entity, has hybrid_card_id {graph.tql(_graph_id(source))}; "
        "in_category (member: $b, category: $c); $c has category_name $cn; "
        "located_in (contained: $b, container: $s); "
    )
    if not graph.read(start, "cn"):
        raise LookupError("business is not in the graph yet")

    # Suburb centres are only a first pass (a business can sit away from its
    # suburb's centre, hence the buffers); the caller measures real distance.
    reach = radius_km + 2 * _SUBURB_BUFFER_KM
    ids = {row[0] for row in graph.read(
        start
        + "goes_with (from-category: $c, to-category: $d); "
        "in_category (member: $o, category: $d); "
        "$o has hybrid_card_id $oid, has is_active true; "
        "located_in (contained: $o, container: $t); "
        # Compared by name: `$t is $s` here crashes TypeDB's query planner (QPL1).
        "$s has name $sn; $t has name $tn; "
        "{ $sn == $tn; } or "
        "{ $n isa nearby, links (region-a: $s, region-b: $t), has distance_km $km; "
        f"$km <= {reach}; }};",
        "oid",
    )}
    return businesses_for(db, ids)


def _sql_candidates(db: Session, source: Business) -> list[Business]:
    """The same rule without TypeDB: every business of a kind that goes with this."""
    kinds = categories.goes_with().get(categories.category_key(source.category), ())
    if not kinds:
        return []
    return db.query(Business).filter(
        func.fold_accents(Business.category).in_(sorted(kinds))).all()


@router.get("/related")
def related(
    business_id: int = Query(..., ge=1, description="Start from this business"),
    radius_km: float = Query(3.0, ge=0.1, le=5.0),
    limit: int = Query(5, ge=1, le=20),
    db: Session = Depends(get_db),
):
    """Other kinds of place near a business that go well with it. Ranked by
    community reviews, review recency, then proximity — never by payment."""
    source = db.get(Business, business_id)
    if source is None or source.is_active is False:
        raise HTTPException(status_code=404, detail="business not found")

    engine, candidates = "fallback", []
    located = source.lat is not None and source.lng is not None
    if located:
        if os.getenv("TYPEDB_ENABLED", "false").lower() == "true":
            try:
                candidates = _graph_candidates(db, source, radius_km)
                engine = "graph"
            except Exception as exc:
                logger.warning("related graph engine failed, using fallback: %s",
                               _graph_failure_summary(exc))
        if engine == "fallback":
            candidates = _sql_candidates(db, source)

    nearby = []
    for biz in candidates:
        if (biz.id == source.id or biz.is_active is False
                or biz.lat is None or biz.lng is None):
            continue
        distance = haversine_km(source.lat, source.lng, biz.lat, biz.lng)
        if distance <= radius_km:
            nearby.append((biz, distance))

    results = ranked_results(db, nearby, limit)
    if results:
        message = (f"{len(results)} place{'s' if len(results) != 1 else ''} nearby that "
                   f"go{'es' if len(results) == 1 else ''} with {source.name}, ranked by "
                   "community experience. I don't pick favourites — you decide!")
    else:
        message = f"Nothing on the loop near {source.name} goes with it yet."
    return {
        "engine": engine,
        "business_id": source.id,
        "radius_km": radius_km,
        "results": results,
        "total_results": len(nearby),
        "message": message,
    }
