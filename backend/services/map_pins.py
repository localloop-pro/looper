"""LocalLoop map posts (news, offers, sales, events ...) for /api/search.

The map feeds every public pin to POST /api/ingest/localloop-pin; this
module answers "what is on in this block?" beside the business results.
Pins are information about a block: they never rank businesses
(BRIDGE-CONTRACT-v1 §7), which is why this lives outside routes/search.py
and its static anti-bias guard.
"""
import re
from datetime import datetime, timezone
from urllib.parse import quote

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
AREA_PAGE = "https://localloop.ai/listings.html?place="

# "Bondi NSW 2026" is in Bondi. "Bondi Beach" and "Bondi Junction" are not.
# The map uses the same rule (server/platform/zone-fan-stats.mjs).
_PLACE_TAIL = re.compile(r"\s+(?:nsw|new south wales|act|vic|victoria|qld|queensland|sa|south australia|"
                         r"wa|western australia|tas|tasmania|nt|northern territory|\d{4})(?:\s.*)?$")


def in_suburb(locality: str | None, suburb: str) -> bool:
    """Exact area match, so listings never bleed between neighbouring blocks."""
    want = " ".join((fold_accents(suburb) or "").split())
    parts = (" ".join(part.split()) for part in (fold_accents(locality) or "").split(","))
    return any(part == want or _PLACE_TAIL.sub("", part) == want for part in parts)


def area_url(suburb: str) -> str:
    """The area's own public listings page on the map."""
    return AREA_PAGE + quote(suburb)


def nearby(db: Session, search_tokens: list, category: str | None,
           lat: float | None, lng: float | None, radius_km: float,
           limit: int, haversine_km,
           place_tokens: list | None = None, area=None) -> list[SearchPin]:
    """LocalLoop map posts that match the question and sit inside the radius.

    A category word ("news", "deals") selects that category; any other word
    must appear in the pin's title, summary, locality, place or subcategory.
    When the question names a suburb (`area`, services/blocks.py), or names a
    place and gives no position, the pin must be in exactly that suburb; the
    radius does not apply. "What's on in Bondi?" lists everything active there. Expired and inactive pins are left out. Sorted by distance, then newest:
    never by who posted or paid (BRIDGE-CONTRACT-v1 §7)."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    query = (db.query(LocalLoopPin)
             .filter(LocalLoopPin.active.is_not(False))
             .filter(or_(LocalLoopPin.expires_at.is_(None), LocalLoopPin.expires_at > now)))

    wanted = {PIN_CATEGORY_WORDS[t] for t in search_tokens if t in PIN_CATEGORY_WORDS}
    if category in PIN_CATEGORY_WORDS.values():
        wanted.add(category)
    subject = [t for t in search_tokens if t not in PIN_CATEGORY_WORDS]
    # The person's own words win over a category the app guessed from them:
    # Jarvis sends "what's on in Bondi?" as q="what's on events".
    everything = bool(area and area.everything and not category)
    if everything:
        wanted = set()
    if not wanted and not subject and not everything:
        return []
    if wanted:
        query = query.filter(LocalLoopPin.category.in_(sorted(wanted)))
    rows = []
    if subject and not everything:
        conditions = []
        for term in subject:
            pattern = f"%{term}%"
            for column in (LocalLoopPin.title, LocalLoopPin.summary, LocalLoopPin.locality,
                           LocalLoopPin.place_name, LocalLoopPin.subcategory):
                conditions.append(func.fold_accents(column).like(pattern))
        rows = query.filter(or_(*conditions)).all()
    if not rows and (wanted or everything):
        # "any news around here": the filler words matched no pin text, so
        # the category word alone decides.
        rows = query.all()

    found = []
    for pin in rows:
        # The named place decides. The venue name is not a place: "Bondi Pizza"
        # can be in Byron Bay.
        named = area.name if area else " ".join(place_tokens or []) if lat is None else ""
        if named and not in_suburb(pin.locality, named):
            continue
        distance = None
        if lat is not None and lng is not None:
            distance = haversine_km(lat, lng, pin.lat, pin.lng)
            if distance > radius_km and not area:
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

