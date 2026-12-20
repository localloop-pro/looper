"""LocalLoop map posts (news, offers, sales, events ...) for /api/search.

The map feeds every public pin to POST /api/ingest/localloop-pin; this
module answers "what is on in this block?" beside the business results.
Pins are information about a block: they never rank businesses
(BRIDGE-CONTRACT-v1 §7), which is why this lives outside routes/search.py
and its static anti-bias guard.
"""
import re
from datetime import datetime, timezone

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from models import LocalLoopPin, fold_accents
from schemas import SearchPin

# LocalLoop map categories as a person says them ("news", "deals", "jobs").
PIN_CATEGORY_WORDS = {
    "news": "News", "event": "Events", "events": "Events",
    "offer": "Offers", "offers": "Offers", "deal": "Offers", "deals": "Offers",
    "special": "Offers", "specials": "Offers", "discount": "Offers", "discounts": "Offers",
    "sale": "Sales", "sales": "Sales", "selling": "Sales",
    "accommodation": "Accommodation", "stay": "Accommodation", "room": "Accommodation",
    "job": "Job-Offers", "jobs": "Job-Offers", "hiring": "Job-Offers", "vacancy": "Job-Offers",
    "food": "Food", "delivery": "Fetch_Deliveries", "deliveries": "Fetch_Deliveries",
}
PIN_LIMIT = 10


def nearby(db: Session, search_tokens: list, category: str | None,
           lat: float | None, lng: float | None, radius_km: float,
           limit: int, haversine_km,
           place_tokens: list | None = None) -> list[SearchPin]:
    """LocalLoop map posts that match the question and sit inside the radius.

    A category word ("news", "deals") selects that category; any other word
    must appear in the pin's title, summary, locality, place or subcategory.
    When the question names a place and gives no position, the pin must be
    in that place. Expired and inactive pins are left out. Sorted by distance, then newest:
    never by who posted or paid (BRIDGE-CONTRACT-v1 §7)."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    query = (db.query(LocalLoopPin)
             .filter(LocalLoopPin.active.is_not(False))
             .filter(or_(LocalLoopPin.expires_at.is_(None), LocalLoopPin.expires_at > now)))

    wanted = {PIN_CATEGORY_WORDS[t] for t in search_tokens if t in PIN_CATEGORY_WORDS}
    if category in PIN_CATEGORY_WORDS.values():
        wanted.add(category)
    subject = [t for t in search_tokens if t not in PIN_CATEGORY_WORDS]
    if not wanted and not subject:
        return []
    if wanted:
        query = query.filter(LocalLoopPin.category.in_(sorted(wanted)))
    rows = []
    if subject:
        conditions = []
        for term in subject:
            pattern = f"%{term}%"
            for column in (LocalLoopPin.title, LocalLoopPin.summary, LocalLoopPin.locality,
                           LocalLoopPin.place_name, LocalLoopPin.subcategory):
                conditions.append(func.fold_accents(column).like(pattern))
        rows = query.filter(or_(*conditions)).all()
    if not rows and wanted:
        # "any news around here": the filler words matched no pin text, so
        # the category word alone decides.
        rows = query.all()

    found = []
    for pin in rows:
        if place_tokens and lat is None:
            # "news in Bondi" with no position: the named place decides.
            # The venue name is not a place: "Bondi Pizza" can be in Byron Bay.
            where = re.findall(r"\w+", fold_accents(pin.locality) or "")
            if not all(word in where for word in place_tokens):
                continue
        distance = None
        if lat is not None and lng is not None:
            distance = haversine_km(lat, lng, pin.lat, pin.lng)
            if distance > radius_km:
                continue
        found.append((distance, pin))
    found.sort(key=lambda item: (item[0] if item[0] is not None else 999.0,
                                 -(item[1].source_updated_at or item[1].created_at or now).timestamp()))
    return [SearchPin(
        pin_id=pin.pin_id, category=pin.category, subcategory=pin.subcategory,
        title=pin.title, summary=pin.summary, locality=pin.locality,
        place_name=pin.place_name, po_box=pin.po_box, lat=pin.lat, lng=pin.lng,
        distance_km=round(distance, 1) if distance is not None else None,
        business_name=pin.business_name, public_url=pin.public_url,
        expires_at=pin.expires_at,
    ) for distance, pin in found[:max(limit, PIN_LIMIT)]]


def pins_only_message(pins: list[SearchPin]) -> str:
    kinds = sorted({p.category.replace("_", " ").replace("-", " ").lower() for p in pins})
    what = " and ".join(kinds) if len(kinds) <= 2 else "community"
    n = len(pins)
    return (f"No business is listed for that yet, but the map has {n} {what} "
            f"post{'s' if n != 1 else ''} in this block.")

