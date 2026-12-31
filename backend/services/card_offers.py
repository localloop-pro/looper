"""Public offers a business shows on its HybridCard, for /api/search.

HybridCard already sends these through the signed receivers (deals, jobs,
gift cards); this module puts the active ones beside the business. The sender
withdraws VIP-only, paused, expired and deleted deals (active=False), so an
active row is one the card shows to everybody.

Offers are information: they can make a business eligible for "any deals near
me?", but they never change its order (BRIDGE-CONTRACT-v1 §7). That is why
this lives outside routes/search.py and its static anti-bias guard.

Rentals are left out: HybridCard never tells us when one closes
(.SEED/decisions/273-listing-receiver.md), so a let room would stay listed.
"""
import string

from sqlalchemy import func, literal, null, select, union_all
from sqlalchemy.orm import Session

from models import Business, Deal, HybridCardListing
from schemas import CardOffer

KINDS = ("deal", "giftcard", "job")
MAX_PER_CARD = 10

_DEALS = frozenset({"deal"})
_GIFTS = frozenset({"giftcard"})
_JOBS = frozenset({"job"})
# What a person says -> the kinds of offer they mean.
KIND_WORDS = {
    **dict.fromkeys(("deal", "deals", "offer", "offers", "special", "specials",
                     "discount", "discounts", "promotion", "promotions"), _DEALS),
    **dict.fromkeys(("gift", "gifts", "giftcard", "giftcards", "voucher", "vouchers"), _GIFTS),
    **dict.fromkeys(("job", "jobs", "hiring", "vacancy", "vacancies"), _JOBS),
}
# Words that add nothing to "any deals around here?".
_FILLER = frozenset({"any", "all", "show", "see", "there", "here", "have", "got", "get",
                     "nearby", "around", "today", "now", "card", "cards", "local"})


def _words(tokens: list[str]) -> list[str]:
    """Tokens as typed keep their punctuation ("deals?"); compare without it."""
    return [w for w in (t.strip(string.punctuation + "’") for t in tokens) if w]


def asked_kinds(tokens: list[str]) -> frozenset[str]:
    """Kinds of offer named in the question ("deals" -> deal)."""
    tokens = _words(tokens)
    return frozenset().union(*(KIND_WORDS.get(t, frozenset()) for t in tokens))


def eligible_business_ids(db: Session, tokens: list[str]) -> set[int]:
    """Businesses to add because they have what was asked for.

    Only for a question about offers alone ("any deals"). "Pizza deals" names
    a thing, so the thing keeps deciding which businesses match."""
    kinds = asked_kinds(tokens)
    tokens = _words(tokens)
    if not kinds or any(t not in KIND_WORDS and t not in _FILLER for t in tokens):
        return set()
    ids: set[int] = set()
    if "deal" in kinds:
        ids.update(i for (i,) in db.query(Deal.business_id).filter(Deal.active == True))
    listing_kinds = sorted(kinds - _DEALS)
    if listing_kinds:
        ids.update(i for (i,) in db.query(Business.id)
                   .join(HybridCardListing,
                         HybridCardListing.hybrid_card_id == Business.hybrid_card_id)
                   .filter(HybridCardListing.active == True,
                           HybridCardListing.kind.in_(listing_kinds)))
    return ids


def for_businesses(db: Session, businesses, tokens: list[str]) -> dict[int, list[CardOffer]]:
    """Active offers per business: the asked kind first, then newest.

    One statement for the whole page, whatever its size (issue #113 budget)."""
    ids = [b.id for b in businesses]
    if not ids:
        return {}
    deals = (select(literal("deal").label("kind"), Deal.business_id, Deal.id, Deal.title,
                    Deal.short_description,
                    func.coalesce(Deal.source_updated_at, Deal.updated_at).label("stamp"))
             .where(Deal.business_id.in_(ids), Deal.active == True))
    listings = (select(HybridCardListing.kind, Business.id, HybridCardListing.id,
                       HybridCardListing.title, null(),
                       func.coalesce(HybridCardListing.source_updated_at,
                                     HybridCardListing.updated_at))
                .join(Business, Business.hybrid_card_id == HybridCardListing.hybrid_card_id)
                .where(Business.id.in_(ids), HybridCardListing.active == True,
                       HybridCardListing.kind.in_(KINDS)))
    asked = asked_kinds(tokens)

    def order(row):
        kind, _, row_id, _, _, stamp = row
        return (kind not in asked, KINDS.index(kind),
                -(stamp.timestamp() if stamp else 0), -row_id)

    found: dict[int, list[CardOffer]] = {}
    for kind, business_id, _, title, summary, _ in sorted(
            db.execute(union_all(deals, listings)).all(), key=order):
        offers = found.setdefault(business_id, [])
        if title and title.strip() and len(offers) < MAX_PER_CARD:
            offers.append(CardOffer(kind=kind, title=title.strip(), summary=summary or None))
    return found
