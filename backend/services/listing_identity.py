"""Which stored listing is a HybridCard listing event about? (looper#273)

HybridCard sends no listing id today. The only identity it honours is
card + kind + title + category: when a job is renamed it sends active:false
with the OLD title and category, then active:true with the new ones. So that
is the fallback key, compared exactly as sent.

Known limit of the fallback: two listings on one card with the same kind,
title and category are one listing here, and closing either withdraws it.
listing_id removes that limit and is used whenever the sender provides it.

Events can arrive out of order across that change, so each row also keeps the
fallback key it was created under (pre_id_key). A late event without an id
finds the row through it and meets the normal updated_at check.
"""
import hashlib
import json

from sqlalchemy.orm import Session

from models import HybridCardListing
from schemas import HybridCardListingPayload


def _key(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def find_listing(
    db: Session, payload: HybridCardListingPayload,
) -> tuple[HybridCardListing | None, str, str]:
    """Return (stored row or None, its listing_key, the event's fallback key)."""
    fallback = _key("title", payload.hybrid_card_id, payload.event_kind,
                    payload.title, payload.category)
    rows = db.query(HybridCardListing)
    if not payload.listing_id:
        # Several rows with ids can share a fallback key; the newest decides.
        row = (rows.filter(HybridCardListing.pre_id_key == fallback)
               .order_by(HybridCardListing.source_updated_at.desc()).first())
        return row, row.listing_key if row else fallback, fallback
    key = _key("id", payload.hybrid_card_id, payload.event_kind, payload.listing_id)
    # First event with an id: take over the row stored before ids were sent,
    # otherwise that old row would stay active with nothing left to withdraw it.
    row = (rows.filter(HybridCardListing.listing_key == key).first()
           or rows.filter(HybridCardListing.listing_key == fallback).first())
    return row, key, fallback
