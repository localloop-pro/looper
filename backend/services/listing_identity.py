"""Which stored listing is a HybridCard listing event about? (looper#273)

HybridCard sends no listing id today. The only identity it honours is
card + kind + title + category: when a job is renamed it sends active:false
with the OLD title and category, then active:true with the new ones. So that
is the fallback key, compared exactly as sent.

Known limit of the fallback: two listings on one card with the same kind,
title and category are one listing here, and closing either withdraws it.
listing_id removes that limit and is used whenever the sender provides it.
"""
import hashlib
import json

from sqlalchemy.orm import Session

from models import HybridCardListing
from schemas import HybridCardListingPayload


def _key(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def find_listing(db: Session, payload: HybridCardListingPayload) -> tuple[HybridCardListing | None, str]:
    """Return (stored row or None, the listing_key this event belongs under)."""
    def by_key(key: str) -> HybridCardListing | None:
        return db.query(HybridCardListing).filter(HybridCardListing.listing_key == key).first()

    fallback = _key("title", payload.hybrid_card_id, payload.event_kind,
                    payload.title, payload.category)
    if not payload.listing_id:
        return by_key(fallback), fallback
    key = _key("id", payload.hybrid_card_id, payload.event_kind, payload.listing_id)
    # First event with an id: take over the row stored before ids were sent,
    # otherwise that old row would stay active with nothing left to withdraw it.
    return by_key(key) or by_key(fallback), key
