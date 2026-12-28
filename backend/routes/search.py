"""LOOPER API — Search Routes — Neutral, review-backed business discovery"""
import math
import os
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from sqlalchemy import func
from models import Business, Deal, Review, fold_accents, get_db
from routes.params import OptionalLatitude, OptionalLongitude, RadiusKm
from schemas import SearchResponse, SearchResult
from services import blocks, map_pins, query_terms, telemetry
from services.graph import places

router = APIRouter(prefix="/api", tags=["search"])


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Calculate distance between two lat/lng points in km.

    Clamps intermediate value to [0, 1] to avoid ValueError from floating-point
    rounding at antipodal or near-antipodal coordinates (issue #123).
    """
    R = 6371
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (math.sin(dlat / 2) ** 2 +
         math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) *
         math.sin(dlng / 2) ** 2)
    a = max(0.0, min(1.0, a))
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


_STATS_CHUNK = 500  # stay well under SQLite's bound-parameter limit


def review_stats(db: Session, business_ids) -> dict[int, tuple[int, float | None, object]]:
    """Public-review count, average rating and latest review time for many
    businesses in one GROUP BY per 500 ids (issue #30: replaces three
    queries per business). Businesses without public reviews are absent;
    callers default them to (0, None, None) — what the old per-business
    count/avg/max queries returned.
    """
    ids = list(dict.fromkeys(business_ids))
    stats = {}
    for start in range(0, len(ids), _STATS_CHUNK):
        rows = (db.query(Review.business_id,
                         func.count(Review.id),
                         func.avg(Review.rating),
                         func.max(Review.created_at))
                .filter(Review.business_id.in_(ids[start:start + _STATS_CHUNK]),
                        Review.is_public == True)
                .group_by(Review.business_id)
                .all())
        for business_id, count, avg, latest in rows:
            stats[business_id] = (count, avg, latest)
    return stats


_NO_REVIEWS = (0, None, None)


def top_reviews(db: Session, business_ids) -> dict[int, str | None]:
    """Most recent public-review excerpt for many businesses.

    Rows are ordered once per bounded id chunk, then the first row for each
    business is selected in Python. The id tie-break makes the old SQLite
    insertion-order behaviour explicit for equal ``created_at`` values.
    """
    ids = list(dict.fromkeys(business_ids))
    tops: dict[int, str | None] = {business_id: None for business_id in ids}
    for start in range(0, len(ids), _STATS_CHUNK):
        rows = (db.query(Review)
                .filter(Review.business_id.in_(ids[start:start + _STATS_CHUNK]),
                        Review.is_public == True)
                .order_by(Review.created_at.desc(), Review.id.asc())
                .all())
        seen = set()
        for review in rows:
            if review.business_id in seen:
                continue
            seen.add(review.business_id)
            if review.review_text:
                excerpt = review.review_text[:150]
                if len(review.review_text) > 150:
                    excerpt += "..."
                tops[review.business_id] = f'"{excerpt}"'
    return tops


def card_urls(db: Session, businesses) -> dict[int, str | None]:
    """Resolve public card URLs for a page with bounded batched deal reads."""
    businesses = list(businesses)
    carded_ids = list(dict.fromkeys(
        biz.id for biz in businesses if biz.hybrid_card_id
    ))
    deal_urls: dict[int, str | None] = {}
    chunks = [
        carded_ids[start:start + _STATS_CHUNK]
        for start in range(0, len(carded_ids), _STATS_CHUNK)
    ]
    # A non-empty result page always spends the same one deal statement even
    # when that particular page has no carded business (issue #113 budget).
    if businesses and not chunks:
        chunks = [[]]
    for chunk in chunks:
        rows = (db.query(Deal.business_id, Deal.public_card_url)
                .filter(Deal.business_id.in_(chunk),
                        Deal.active == True,
                        Deal.public_card_url.is_not(None))
                .order_by(Deal.id.asc())
                .all())
        for business_id, public_card_url in rows:
            deal_urls.setdefault(business_id, public_card_url)

    return {
        biz.id: (
            (deal_urls.get(biz.id) or biz.website)
            if biz.hybrid_card_id else None
        )
        for biz in businesses
    }


def _read_fallback_km() -> float:
    """LOOPER_SEARCH_FALLBACK_KM, read once at startup (default 10 km).

    float() accepts "inf", "nan" and overflows like "1e309" (-> inf); an
    infinite radius would return every business and serialize
    widened_to_km as null, so anything not finite and positive is 10."""
    try:
        km = float(os.getenv("LOOPER_SEARCH_FALLBACK_KM", "10"))
    except ValueError:
        return 10.0
    return km if math.isfinite(km) and km > 0 else 10.0


# Widened radius for one retry when nothing matches inside radius_km
# (looper#73). Never smaller than the caller's radius_km.
FALLBACK_KM = _read_fallback_km()

# The order results.sort() below really uses, in words (looper#73, §4.7).
ORDER_TEXT = "best match first, then most community reviews, then nearest"


def _split_place_words(tokens: list[str]) -> tuple[list[str], list[str]]:
    """Split folded query tokens into (subject words, place words).

    Place words are whole known suburb names (/api/discover's SUBURB_COORDS,
    longest first so "bondi junction" wins over "bondi"). Trailing
    punctuation is ignored when comparing ("Bondi Junction?")."""
    # Imported here: routes.discover imports this module at load time.
    from routes.discover import SUBURB_COORDS
    places = sorted((key.split() for key in SUBURB_COORDS), key=len, reverse=True)
    words = [t.strip(".,!?;:") for t in tokens]
    subject, place = [], []
    i = 0
    while i < len(tokens):
        hit = next((p for p in places if words[i:i + len(p)] == p), None)
        if hit:
            place.extend(hit)
            i += len(hit)
        else:
            subject.append(tokens[i])
            i += 1
    return subject, place


def _km(value: float) -> str:
    """1.5 -> "1.5", 10.0 -> "10"."""
    return f"{round(value, 1):g}"


@router.get("/search", response_model=SearchResponse, response_model_exclude_unset=True)
def search_businesses(
    q: str = Query(..., min_length=1, max_length=200, description="Search query (1-200 characters; longer returns 422)"),
    lat: OptionalLatitude = None,
    lng: OptionalLongitude = None,
    radius_km: float = Query(5.0, ge=0.1, le=5000.0),
    category: str | None = Query(None),
    limit: int = Query(5, ge=1, le=20),
    ask: str | None = Query(None, max_length=200, description=(
        "The person's own words, e.g. 'any bakeries near Bondi?'. When they name a place "
        "and a thing, answers come from that place, or from the next place out that has one")),
    intent: str | None = Query(None, description="Caller-classified intent (telemetry only, never ranking)"),
    session: str | None = Query(None, description="Anonymous session id (telemetry only)"),
    db: Session = Depends(get_db),
):
    """Search businesses by name, category, or description. Ranked by verifiable data ONLY:
    1. Relevance (category match > name match > suburb match > description)
    2. Review count (more reviews = more community trust)
    3. Proximity (if location provided)
    NEVER ranks by sponsorship, payment, or editor preference.

    When lat/lng are given and nothing matches inside radius_km, the same
    candidates are filtered once more with FALLBACK_KM and the response sets
    ``widened_to_km`` (looper#73). The sort is identical in both passes.

    When ``ask`` names a place and a thing, the place decides instead of the
    radius (services/blocks.py). With no answer in any block, or no ``ask``,
    the search is exactly as above."""

    # IS NOT false (not != false): NULL-safe, so legacy NULL rows stay visible
    query = db.query(Business).filter(Business.is_active.is_not(False))
    if category:
        query = query.filter(Business.category == category)

    question = blocks.read_question(ask) if ask else None
    area = blocks.read_area(ask) if ask else None
    answer = None
    if question:
        answer = blocks.find_answer(
            question.block, [biz for biz in query.all() if blocks.matches(question, biz)])

    tokens = [fold_accents(t.strip()) for t in q.split() if len(t.strip()) > 1]
    stopwords = {"near", "the", "a", "an", "in", "at", "on", "is", "are", "was", "for", "to", "of", "and", "or", "i", "me", "my", "what", "where", "who", "how", "find", "good", "best", "great"}
    # Place words ("Bondi Junction") say where, not what (looper#143): when
    # the question also names a thing ("vet"), only that thing decides which
    # businesses match, and the place only scores against the suburb field.
    # A place-only question ("Bondi") keeps matching every field as before.
    subject_tokens, place_tokens = _split_place_words(tokens)
    search_tokens = [t for t in subject_tokens if t not in stopwords]
    place_groups = query_terms.expand(place_tokens) if search_tokens else []

    if not search_tokens:
        search_tokens = [t for t in tokens if t not in stopwords]

    if not search_tokens:
        search_tokens = tokens  # fallback if all words are stopwords

    groups = query_terms.expand(search_tokens)

    from sqlalchemy import or_
    conditions = []
    for term in sorted({t.text for group in groups for t in group}):
        pattern = f"%{term}%"
        conditions.append(func.fold_accents(Business.name).like(pattern))
        conditions.append(func.fold_accents(Business.category).like(pattern))
        conditions.append(func.fold_accents(Business.suburb).like(pattern))
        conditions.append(func.fold_accents(Business.description).like(pattern))

    # No tokens -> no text filter (an empty or_() was a silent no-op, and is
    # deprecated in SQLAlchemy 2.1).
    if conditions:
        query = query.filter(or_(*conditions))

    if answer and answer.businesses:
        businesses, groups, place_groups = answer.businesses, question.groups, []
        lat, lng = places.centre(question.block) or (lat, lng)
    else:
        businesses, answer = query.all(), None

    # Text-matching candidates with their distance. The radius filter runs
    # on this list, so the widened pass needs no second SQL query.
    candidates = []
    for biz in businesses:
        fields = {
            "category": fold_accents(biz.category),
            "name": fold_accents(biz.name),
            "suburb": fold_accents(biz.suburb),
            "description": fold_accents(biz.description),
        }
        # LIKE is a substring prefilter; drop rows whose only hit is an
        # added alternative in the middle of a word ("hair" in "chair").
        if not any(query_terms.group_matches(g, v) for g in groups for v in fields.values()):
            continue

        # Distance if coords available
        distance = None
        if lat is not None and lng is not None and biz.lat is not None and biz.lng is not None:
            distance = haversine_km(lat, lng, biz.lat, biz.lng)
        candidates.append((biz, fields, distance))

    def within(km: float):
        return [c for c in candidates if c[2] is None or c[2] <= km]

    in_range = candidates if answer else within(radius_km)
    widened_to_km = None
    # One widened pass at most: only with a location, only when the first
    # pass is empty, and only if it actually widens.
    if not in_range and lat is not None and lng is not None and FALLBACK_KM > radius_km:
        widened_to_km = FALLBACK_KM
        in_range = within(widened_to_km)

    # Score and rank by review count + recency (verifiable data only)
    # One batched review-stats query for every candidate (issue #30).
    stats = review_stats(db, [biz.id for biz, _, _ in in_range])
    results = []
    for biz, fields, distance in in_range:
        review_count, avg_rating, _latest = stats.get(biz.id, _NO_REVIEWS)

        # Relevance score: boost category/name matches over generic suburb
        # matches (accent-folded on both sides, same as the SQL filter)
        # One score per query word: an expanded word counts once, no matter
        # how many of its alternatives hit.
        relevance = 0
        for group in groups:
            if query_terms.group_matches(group, fields["category"]):
                relevance += 5  # category match = highest relevance
            if query_terms.group_matches(group, fields["name"]):
                relevance += 3  # name match
            if query_terms.group_matches(group, fields["suburb"]):
                relevance += 2  # suburb match
            if query_terms.group_matches(group, fields["description"]):
                relevance += 1
        for group in place_groups:
            if query_terms.group_matches(group, fields["suburb"]):
                relevance += 2  # suburb match, never a name match (#143)

        results.append({
            "business": biz,
            "review_count": review_count,
            "avg_rating": round(avg_rating, 1) if avg_rating else None,
            "distance_km": round(distance, 1) if distance is not None else None,
            "relevance": relevance,
        })

    # rank_boost and other paid signals never affect sort (BRIDGE-CONTRACT-v1 §7).
    results.sort(key=lambda r: (-r["relevance"], -r["review_count"], r["distance_km"] if r["distance_km"] is not None else 999))

    page = results[:limit]
    page_businesses = [r["business"] for r in page]
    tops = top_reviews(db, [biz.id for biz in page_businesses])
    urls = card_urls(db, page_businesses)
    ranked = []
    for r in page:
        biz = r["business"]
        # HybridCard connection: informational link only — NEVER a ranking input (§7).
        ranked.append(SearchResult(
            business_id=biz.id,
            name=biz.name,
            category=biz.category,
            address=biz.address,
            lat=biz.lat,
            lng=biz.lng,
            review_count=r["review_count"],
            avg_rating=r["avg_rating"],
            top_review=tops.get(biz.id),
            distance_km=r["distance_km"],
            website=biz.website,
            card_url=urls.get(biz.id),
        ))

    if answer:
        message = _block_message(question, answer, len(results))
    else:
        message = _message(q, category, ranked, radius_km, widened_to_km)
    # LocalLoop map posts (news, offers, sales ...) in the same block — shown
    # beside the businesses, never ranked against them.
    pins = map_pins.nearby(db, search_tokens, category, lat, lng,
                           widened_to_km or radius_km, limit, haversine_km,
                           place_tokens=place_tokens, area=area)
    if not answer and not ranked and pins:
        message = map_pins.pins_only_message(pins)

    telemetry.log_query(
        db, q, intent=intent or "search", session_id=session,
        response_text=f"{message} [{', '.join(r.name for r in ranked[:5])}]",
    )

    return SearchResponse(
        query=q,
        results=ranked,
        pins=pins,
        message=message,
        total_results=len(results),
        widened_to_km=widened_to_km,
        **({"place": blocks.describe([question.block])[0],
            "found_in": blocks.describe(answer.found_in)} if answer else {}),
        **({"listings_url": map_pins.area_url(area.name), "area": area.name} if area else {}),
    )


def _block_message(question, answer, total: int) -> str:
    """Says where the answer is, and that it is not where they asked if so."""
    asked, where = question.block[1], blocks.names(answer.found_in)
    if answer.found_in == [question.block]:
        lead = f"I found {total} for '{question.subject}' in {where}"
    else:
        lead = (f"Nothing for '{question.subject}' in {asked} yet, so I looked wider "
                f"and found {total} in {where}")
    if total == 1:
        return f"{lead}."
    return f"{lead}: {ORDER_TEXT}. I don't pick favorites — you decide! ✨"


def _message(q: str, category: str | None, ranked: list, radius_km: float,
             widened_to_km: float | None) -> str:
    """Neutral, plain-text answer (the #37 contract: renderers may insert it
    as text). Describes the real sort order and never invites an action
    that needs LOOPER_PUBLIC_WRITES (POST onboard/reviews/pins 403 by default)."""
    category = " ".join(category.split()) if category else ""
    kind = f"{category} " if category else ""
    if not ranked:
        where = f"within {_km(widened_to_km)} km" if widened_to_km else "near here"
        return f"No one's listed for '{q}' {where} yet."

    lead = ""
    if widened_to_km:
        nearest = min((r.distance_km for r in ranked if r.distance_km is not None), default=None)
        lead = f"Nothing within {_km(radius_km)} km for '{q}'. "
        if nearest is not None:
            lead += f"The nearest match is {_km(nearest)} km away. "

    if len(ranked) == 1:
        n = ranked[0].review_count
        return (f"{lead}Here's the only {kind}match for '{q}'. "
                f"It has {n} community review{'s' if n != 1 else ''}.")
    return (f"{lead}Here are {len(ranked)} {kind}options for '{q}': "
            f"{ORDER_TEXT}. I don't pick favorites — you decide! ✨")


@router.get("/businesses")
def list_businesses(
    category: str | None = Query(None),
    lat: OptionalLatitude = None,
    lng: OptionalLongitude = None,
    radius_km: RadiusKm = 5.0,
    limit: int = Query(20, ge=1, le=50),
    db: Session = Depends(get_db),
):
    """List businesses, optionally filtered by category and location."""
    query = db.query(Business).filter(Business.is_active.is_not(False))
    if category:
        query = query.filter(Business.category == category)

    # Eligibility and ranking must see every candidate before the page limit.
    # Missing business coordinates retain the existing inclusion policy.
    candidates = []
    for biz in query.all():
        distance = None
        if (lat is not None and lng is not None
                and biz.lat is not None and biz.lng is not None):
            distance = haversine_km(lat, lng, biz.lat, biz.lng)
            if distance > radius_km:
                continue
        candidates.append((biz, distance))

    stats = review_stats(db, [biz.id for biz, _ in candidates])
    # ID makes equal review/distance ties deterministic, matching SQLite's
    # historical insertion order. Unknown distance follows every known one.
    candidates.sort(key=lambda item: (
        -stats.get(item[0].id, _NO_REVIEWS)[0],
        item[1] if item[1] is not None else math.inf,
        item[0].id,
    ))
    results = [{
        "id": biz.id,
        "name": biz.name,
        "category": biz.category,
        "address": biz.address,
        "lat": biz.lat,
        "lng": biz.lng,
        "review_count": stats.get(biz.id, _NO_REVIEWS)[0],
        "distance_km": round(distance, 1) if distance is not None else None,
    } for biz, distance in candidates[:limit]]
    return {"category": category, "count": len(results), "results": results}


def _message(q: str, category: str | None, ranked: list, radius_km: float,
             widened_to_km: float | None) -> str:
    """Neutral, plain-text answer (the #37 contract: renderers may insert it
    as text). Describes the real sort order and never invites an action
    that needs LOOPER_PUBLIC_WRITES (POST onboard/reviews/pins 403 by default)."""
    category = " ".join(category.split()) if category else ""
    kind = f"{category} " if category else ""
    if not ranked:
        where = f"within {_km(widened_to_km)} km" if widened_to_km else "near here"
        return f"No one's listed for '{q}' {where} yet."

    lead = ""
    if widened_to_km:
        nearest = min((r.distance_km for r in ranked if r.distance_km is not None), default=None)
        lead = f"Nothing within {_km(radius_km)} km for '{q}'. "
        if nearest is not None:
            lead += f"The nearest match is {_km(nearest)} km away. "

    if len(ranked) == 1:
        n = ranked[0].review_count
        return (f"{lead}Here's the only {kind}match for '{q}'. "
                f"It has {n} community review{'s' if n != 1 else ''}.")
    return (f"{lead}Here are {len(ranked)} {kind}options for '{q}': "
            f"{ORDER_TEXT}. I don't pick favorites — you decide! ✨")

