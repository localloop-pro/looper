"""LOOPER API — GET /api/within: find an answer in any block of the map.

Places sit inside places: suburb < council < city < state < country. Ask about
any of them and everything nested inside counts, however deep. If that block
has no answer, look in the next block out until one does, and say where the
answer was found.

TypeDB walks the blocks with a recursive function sent with the query (`with
fun`), so nothing has to be stored for "Bondi is in Australia". SQLite applies
the same rule as the fallback.

ANTI-BIAS INVARIANT (BRIDGE-CONTRACT-v1 §7): order is review count, review
recency, then proximity — never discount, source, tier, or any paid signal.
"""
import logging
import os

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from models import Business, fold_accents, get_db
from routes.discover import SUBURB_COORDS, _graph_failure_summary
from routes.related import businesses_for, ranked_results
from routes.search import haversine_km
from services.graph import brain_sync, graph, places

router = APIRouter(prefix="/api", tags=["discover"])
logger = logging.getLogger("looper.within")

# Both functions recurse on their own argument first. That is TypeDB's
# recommended form: one answer table instead of one per place visited.
_BLOCKS_ABOVE = """
with fun blocks_above($place: geo_region) -> { geo_region }:
  match
    { located_in (contained: $place, container: $up); } or
    { let $middle in blocks_above($place);
      located_in (contained: $middle, container: $up); };
  return { $up };
"""
_BLOCKS_INSIDE = """
with fun blocks_inside($place: geo_region) -> { geo_region }:
  match
    $down isa geo_region;  # located_in holds businesses too
    { located_in (contained: $down, container: $place); } or
    { let $middle in blocks_inside($place);
      located_in (contained: $down, container: $middle); };
  return { $down };
"""


def _match(block: places.Block) -> str:
    level, name = block
    return f"match $place isa {level}, has name {graph.tql(name)}; "


class _Graph:
    name = "graph"

    def __init__(self, db: Session):
        self.db = db

    def above(self, block: places.Block) -> set[places.Block]:
        rows = graph.read(
            _BLOCKS_ABOVE + _match(block)
            + "let $up in blocks_above($place); $up isa! $level, has name $name;",
            "level", "name")
        if not rows and block[0] != "country":
            raise LookupError("place is not in the graph yet")
        return {row for row in rows if row[0] in places.LEVELS}

    def inside(self, block: places.Block) -> list[Business]:
        ids = {row[0] for row in graph.read(
            _BLOCKS_INSIDE + _match(block)
            + "{ located_in (contained: $b, container: $place); } or "
              "{ let $down in blocks_inside($place); "
              "located_in (contained: $b, container: $down); }; "
              "$b isa business_entity, has hybrid_card_id $id, has is_active true;",
            "id")}
        return [biz for biz in businesses_for(self.db, ids)
                if brain_sync.certain_suburb(biz.suburb, biz.lat, biz.lng)]


class _Sqlite:
    name = "fallback"

    def __init__(self, db: Session):
        self.db = db

    def above(self, block: places.Block) -> set[places.Block]:
        return places.above(block)

    def inside(self, block: places.Block) -> list[Business]:
        found = []
        for biz in self.db.query(Business).all():
            suburb = brain_sync.certain_suburb(biz.suburb, biz.lat, biz.lng)
            if suburb and (block == ("suburb", suburb)
                           or block in places.above(("suburb", suburb))):
                found.append(biz)
        return found


def _search(engine, block: places.Block, category: str | None):
    """→ (steps outward, the step that answered or None, its businesses)."""
    steps = [[block], *places.by_level(engine.above(block))]
    wanted = fold_accents(category) if category else None
    for step in steps:
        found = {
            biz.id: biz
            for part in step for biz in engine.inside(part)
            if biz.is_active is not False
            and (not wanted or wanted in (fold_accents(biz.category) or ""))
        }
        if found:
            return steps, step, list(found.values())
    return steps, None, []


def _blocks(step) -> list[dict]:
    return [{"level": level, "name": name} for level, name in step or []]


@router.get("/within")
def within(
    place: str = Query(..., min_length=1, max_length=100,
                       description="Suburb, council, city, state or country"),
    category: str | None = Query(None, max_length=100,
                                 description="Business category, e.g. café"),
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
):
    """Businesses anywhere inside a place; if there are none, inside the next
    place out. Ranked by community reviews, review recency, then proximity —
    never by payment."""
    block = places.find(place)
    if block is None:
        raise HTTPException(status_code=404, detail="place not known")

    engine, answer = _Sqlite, None
    if os.getenv("TYPEDB_ENABLED", "false").lower() == "true":
        try:
            answer = _search(_Graph(db), block, category)
            engine = _Graph
        except Exception as exc:
            logger.warning("within graph engine failed, using fallback: %s",
                           _graph_failure_summary(exc))
    if answer is None:
        answer = _search(_Sqlite(db), block, category)
    steps, found_in, businesses = answer

    # Distance only means something from a suburb, not from a whole state.
    centre = SUBURB_COORDS.get(fold_accents(block[1])) if block[0] == "suburb" else None
    results = ranked_results(db, [
        (biz, haversine_km(*centre, biz.lat, biz.lng)
         if centre and biz.lat is not None and biz.lng is not None else None)
        for biz in businesses
    ], limit)

    what = category or "businesses"
    widened = found_in is not None and found_in != [block]
    if not results:
        message = f"Nothing on the loop for {what} in {block[1]} yet, or in the places around it."
    else:
        where = " and ".join(name for _, name in found_in)
        message = (f"Nothing for {what} in {block[1]} yet, so I looked wider and found "
                   f"{len(businesses)} in {where}." if widened else
                   f"{len(businesses)} for {what} in {where}.")
        message += " Ranked by community experience. I don't pick favourites — you decide!"
    return {
        "engine": engine.name,
        "place": _blocks([block])[0],
        "path": [_blocks(step) for step in steps],
        "found_in": _blocks(found_in),
        "widened": widened,
        "category": category,
        "results": results,
        "total_results": len(businesses),
        "message": message,
    }
