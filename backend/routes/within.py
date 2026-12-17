"""LOOPER API — GET /api/within: find an answer in any block of the map.

Ask about a suburb, council, city, state or country; everything nested inside
counts. With no answer there, the next block out is tried (services/blocks.py).

ANTI-BIAS INVARIANT (BRIDGE-CONTRACT-v1 §7): order is review count, review
recency, then proximity — never discount, source, tier, or any paid signal.
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from models import Business, fold_accents, get_db
from routes.related import ranked_results
from routes.search import haversine_km
from services import blocks
from services.graph import places

router = APIRouter(prefix="/api", tags=["discover"])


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

    query = db.query(Business).filter(Business.is_active.is_not(False))
    wanted = fold_accents(category) if category else None
    answer = blocks.find_answer(block, [
        biz for biz in query.all()
        if not wanted or wanted in (fold_accents(biz.category) or "")])
    found_in, businesses = answer.found_in, answer.businesses

    # Distance only means something from a suburb, not from a whole state.
    centre = places.centre(block)
    results = ranked_results(db, [
        (biz, haversine_km(*centre, biz.lat, biz.lng)
         if centre and biz.lat is not None and biz.lng is not None else None)
        for biz in businesses
    ], limit)

    what = category or "businesses"
    widened = bool(found_in) and found_in != [block]
    if not results:
        message = f"Nothing on the loop for {what} in {block[1]} yet, or in the places around it."
    else:
        where = blocks.names(found_in)
        message = (f"Nothing for {what} in {block[1]} yet, so I looked wider and found "
                   f"{len(businesses)} in {where}." if widened else
                   f"{len(businesses)} for {what} in {where}.")
        message += " Ranked by community experience. I don't pick favourites — you decide!"
    return {
        "engine": answer.engine,
        "place": blocks.describe([block])[0],
        "path": [blocks.describe(step) for step in answer.steps],
        "found_in": blocks.describe(found_in),
        "widened": widened,
        "category": category,
        "results": results,
        "total_results": len(businesses),
        "message": message,
    }
