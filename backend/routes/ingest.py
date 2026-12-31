"""LOOPER API — BRIDGE-CONTRACT-v1 receivers (HybridCard → Looper).

Contract rules this file lives by:
- HMAC is verified over the RAW body bytes BEFORE any parsing.
- The sender retries ALL non-2xx and replays events — every handler is
  idempotent on eventId and returns 200 only after a durable commit.
- Retries arrive OUT OF ORDER (each retry is re-signed with a fresh
  timestamp): the sender's payload updated_at is the ordering key, so a
  stale retry never overwrites newer state (it is recorded + 200'd, but
  its field changes are skipped).
- active:false means DEACTIVATE, never delete.
- discount_size / rank_boost are stored/ignored — never ranking inputs.
"""
import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models import BridgeEvent, Business, Deal, HybridCardListing, LocalLoopPin, get_db
from schemas import (HybridCardCardPayload, HybridCardDealPayload,
                     HybridCardListingPayload, LocalLoopPinPayload)
from services import bridge_hmac
from services.bridge_hmac import BridgeAuthError
from services.correlation import emit_bridge
from services.listing_identity import find_listing
from routes.discover import _graph_failure_summary

logger = logging.getLogger("looper.ingest")
router = APIRouter(prefix="/api/ingest", tags=["ingest"])


def _brain_sync(
    hybrid_card_id: str,
    name: str,
    category: str,
    lat: float | None,
    lng: float | None,
    is_active: bool,
    archetype_id: str | None = None,
    sub_type: str | None = None,
    skip_archetype: bool = False,
    slug: str | None = None,
) -> None:
    """Fire-and-forget TypeDB sync (F2.2).  Never raises.

    Accepts scalar values extracted from the Business ORM object before the
    request session closes — avoids DetachedInstanceError when FastAPI runs
    background tasks after the response is sent.

    slug: sender-supplied stable slug (card payload only; deal payloads omit it).
    skip_archetype=True: preserve existing archetype_id/sub_type in TypeDB
    (used by deal events which carry sub_type but not the card-level archetype).
    """
    try:
        import sys
        import os
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "brain"))
        from sync import sync_business  # type: ignore[import]
        sync_business(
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
        )
    except Exception as exc:
        # additive: TypeDB never blocks ingest. One public-safe line (class
        # name and TypeDB code only; see _graph_failure_summary).
        logger.warning("ingest brain sync failed: %s", _graph_failure_summary(exc))

# Real contract payloads are ~2 KB; cap well above that but far below
# anything that could hurt (body is buffered pre-auth and stored in
# bridge_events.payload).
MAX_BODY_BYTES = 64 * 1024


async def _verified_raw_body(request: Request, receiver: str) -> bytes:
    """Read the raw body (bounded) and verify the X-HC-* HMAC headers over it.
    Raises 413 on oversized bodies, 401 on any auth failure."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        emit_bridge(receiver=receiver, outcome="too_large")
        raise HTTPException(status_code=413, detail="payload too large")
    buf = bytearray()
    async for chunk in request.stream():
        buf.extend(chunk)
        if len(buf) > MAX_BODY_BYTES:
            emit_bridge(receiver=receiver, outcome="too_large")
            raise HTTPException(status_code=413, detail="payload too large")
    raw = bytes(buf)
    try:
        bridge_hmac.verify(raw, request.headers)
    except BridgeAuthError:
        emit_bridge(receiver=receiver, outcome="unauthorized")
        raise HTTPException(status_code=401, detail="invalid signature")
    return raw


def _trace_result(receiver: str, event_type: str, event_id: str,
                  sender_ts: datetime | None, result: dict) -> dict:
    """Bridge trace record for a committed (or duplicate) event."""
    outcome = ("duplicate" if result.get("duplicate")
               else "stale_skipped" if result.get("stale") else "processed")
    emit_bridge(receiver=receiver, outcome=outcome, event_type=event_type,
                event_id=event_id, sender_updated_at=sender_ts)
    return result


def _parse_sender_ts(value: str | None) -> datetime | None:
    """Sender updated_at (ISO-8601, e.g. 2026-07-11T00:00:00.000Z) → naive UTC.
    Unparseable/missing → None (event applies unconditionally)."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


# Card-URL events (card.* / partnership.*) that can land on the DEAL receiver
# when the sender has LOOPER_CARD_INGEST_URL unset and falls back to
# LOOPER_INGEST_URL (looper#36). They stay 422 — we never re-dispatch, which
# would hide the misconfiguration — but the answer and trace name the cause.
_CARD_URL_KINDS = ("card", "partnership")


def _misrouted_event_type(raw: bytes) -> str | None:
    """'card.upserted' / 'partnership.removed' etc. when a signed body that
    failed deal validation is really a card-URL event, else None."""
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(body, dict) or body.get("event_kind") not in _CARD_URL_KINDS:
        return None
    return f"{body['event_kind']}.{'upserted' if body.get('active') else 'removed'}"


def _record_event_and_commit(db: Session, event_id: str, event_type: str, raw: bytes,
                             *, stale: bool = False) -> dict:
    """Append the idempotency ledger row and commit. 200 ONLY after the
    commit is durable."""
    db.add(BridgeEvent(event_id=event_id, event_type=event_type,
                       status="stale_skipped" if stale else "processed",
                       payload=raw.decode("utf-8", "replace")))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # Only a genuine eventId replay race counts as duplicate — any other
        # integrity failure must stay non-2xx so the sender retries.
        if db.query(BridgeEvent).filter(BridgeEvent.event_id == event_id).first():
            return {"ok": True, "duplicate": True}
        raise HTTPException(status_code=500, detail="transient conflict, retry")
    result = {"ok": True, "duplicate": False}
    if stale:
        result["stale"] = True
    return result


def _upsert_business(db: Session, *, hybrid_card_id: str, name: str, category: str,
                     lat: float | None, lng: float | None, website: str | None,
                     sender_ts: datetime | None) -> tuple[Business, bool]:
    """Create or update the Business keyed on hybrid_card_id (the bridge key).

    Returns (business, stale) — stale=True means a newer bridge event already
    wrote this business, so this event's field changes were skipped."""
    biz = db.query(Business).filter(Business.hybrid_card_id == hybrid_card_id).first()
    if biz is None:
        biz = Business(hybrid_card_id=hybrid_card_id, source="hybrid_card",
                       name=name, category=category, lat=lat, lng=lng,
                       website=website, is_active=True, bridge_updated_at=sender_ts)
        db.add(biz)
        db.flush()  # need biz.id for FKs before commit
        return biz, False
    if sender_ts and biz.bridge_updated_at and sender_ts < biz.bridge_updated_at:
        return biz, True
    biz.name = name
    biz.category = category
    if lat is not None:
        biz.lat = lat
    if lng is not None:
        biz.lng = lng
    if website:
        biz.website = website
    if sender_ts:
        biz.bridge_updated_at = sender_ts
    return biz, False


@router.post("/hybridcard-deal")
async def ingest_hybridcard_deal(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """Receiver for LooperIngestPayload (deal.upserted / deal.removed)."""
    raw = await _verified_raw_body(request, "hybridcard-deal")
    try:
        payload = HybridCardDealPayload.model_validate_json(raw)
    except ValidationError:
        misrouted = _misrouted_event_type(raw)
        if misrouted:
            # Nothing written and the eventId is not burned, so the same event
            # still lands once the sender points it at /hybridcard-card.
            emit_bridge(receiver="hybridcard-deal", outcome="misrouted",
                        event_type=misrouted)
            raise HTTPException(
                status_code=422,
                detail=("misrouted: card event sent to the deal receiver; set "
                        "LOOPER_CARD_INGEST_URL to /api/ingest/hybridcard-card"))
        emit_bridge(receiver="hybridcard-deal", outcome="invalid_payload")
        # non-2xx → sender retries then dead-letters; the designed outcome
        # for permanently malformed payloads.
        raise HTTPException(status_code=422, detail="invalid payload")

    sender_ts = _parse_sender_ts(payload.updated_at)
    event_type = "deal.upserted" if payload.active else "deal.removed"
    if db.query(BridgeEvent).filter(BridgeEvent.event_id == payload.eventId).first():
        return _trace_result("hybridcard-deal", event_type, payload.eventId, sender_ts,
                             {"ok": True, "duplicate": True})

    biz, _ = _upsert_business(db, hybrid_card_id=payload.hybrid_card_id,
                              name=payload.business_name, category=payload.category,
                              lat=payload.lat, lng=payload.lng,
                              website=payload.public_card_url, sender_ts=sender_ts)

    deal = db.query(Deal).filter(Deal.deal_id == payload.deal_id).first()
    stale = (deal is not None and sender_ts is not None
             and deal.source_updated_at is not None
             and sender_ts < deal.source_updated_at)
    if deal is None:
        deal = Deal(deal_id=payload.deal_id, business_id=biz.id)
        db.add(deal)
    if not stale:
        deal.title = payload.title
        deal.short_description = payload.short_description
        deal.category = payload.category
        deal.pin_type = payload.pin_type
        deal.sub_type = payload.sub_type
        deal.discount_size = payload.discount_size
        deal.lat = payload.lat
        deal.lng = payload.lng
        deal.hours = payload.hours
        deal.public_card_url = payload.public_card_url
        deal.active = payload.active  # deal.removed => False; row kept forever
        if sender_ts:
            deal.source_updated_at = sender_ts

    result = _record_event_and_commit(db, payload.eventId, event_type, raw, stale=stale)
    if not result.get("duplicate") and not stale:
        # Extract scalars while session is open; background task runs after session closes.
        # skip_archetype=True: deal events carry sub_type but not the card-level archetype;
        # preserving the archetype set by the prior card.upserted event prevents a deal
        # update from replacing a card-supplied classifier with the category fallback.
        background_tasks.add_task(
            _brain_sync,
            biz.hybrid_card_id, biz.name or "", biz.category or "other",
            biz.lat, biz.lng, bool(biz.is_active),
            None, payload.sub_type, True,
        )
    return _trace_result("hybridcard-deal", event_type, payload.eventId, sender_ts, result)


@router.post("/hybridcard-card")
async def ingest_hybridcard_card(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """Receiver for card-lifecycle events (card.upserted / card.removed).

    card.removed flips the business is_active flag — its deals stay
    untouched (card unpublish ≠ deal.removed) but the whole business
    disappears from /api/search via the is_active filter.
    """
    raw = await _verified_raw_body(request, "hybridcard-card")
    try:
        payload = HybridCardCardPayload.model_validate_json(raw)
    except ValidationError:
        emit_bridge(receiver="hybridcard-card", outcome="invalid_payload")
        raise HTTPException(status_code=422, detail="invalid payload")

    sender_ts = _parse_sender_ts(payload.updated_at)
    event_type = "card.upserted" if payload.active else "card.removed"
    if db.query(BridgeEvent).filter(BridgeEvent.event_id == payload.eventId).first():
        return _trace_result("hybridcard-card", event_type, payload.eventId, sender_ts,
                             {"ok": True, "duplicate": True})

    biz, stale = _upsert_business(db, hybrid_card_id=payload.hybrid_card_id,
                                  name=payload.business_name, category=payload.category,
                                  lat=payload.lat, lng=payload.lng,
                                  website=payload.public_card_url, sender_ts=sender_ts)
    if not stale:
        biz.is_active = payload.active  # is_verified untouched

    result = _record_event_and_commit(db, payload.eventId, event_type, raw, stale=stale)
    if not result.get("duplicate") and not stale:
        # Extract scalars while session is open; background task runs after session closes.
        # Pass the sender's authoritative slug so TypeDB uses the stable card slug
        # rather than re-deriving it from the business name.
        background_tasks.add_task(
            _brain_sync,
            biz.hybrid_card_id, biz.name or "", biz.category or "other",
            biz.lat, biz.lng, bool(biz.is_active),
            payload.archetype, payload.sub_type, False, payload.slug,
        )
    return _trace_result("hybridcard-card", event_type, payload.eventId, sender_ts, result)


def _brain_sync_pin(pin_id: str, category: str, title: str, lat: float, lng: float,
                    is_active: bool, hybrid_card_id: str | None, po_box: str | None,
                    locality: str | None) -> None:
    """Fire-and-forget TypeDB sync for a LocalLoop map pin. Never raises."""
    try:
        import sys
        import os
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "brain"))
        from sync import sync_pin  # type: ignore[import]
        sync_pin(pin_id=pin_id, category=category, title=title, lat=lat, lng=lng,
                 is_active=is_active, hybrid_card_id=hybrid_card_id, po_box=po_box,
                 locality=locality)
    except Exception as exc:
        logger.warning("ingest pin brain sync failed: %s", _graph_failure_summary(exc))


@router.post("/localloop-pin")
async def ingest_localloop_pin(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """Receiver for LocalLoop map posts (pin.upserted / pin.removed).

    The map sends every pin that reaches or leaves the public map — news,
    offers, sales, events and the rest — so Looper knows what each block
    holds. Same envelope as the HybridCard receivers: HMAC over the raw
    body, idempotent on eventId, the sender's updated_at orders retries,
    active=false deactivates and never deletes.
    """
    raw = await _verified_raw_body(request, "localloop-pin")
    try:
        payload = LocalLoopPinPayload.model_validate_json(raw)
    except ValidationError:
        emit_bridge(receiver="localloop-pin", outcome="invalid_payload")
        raise HTTPException(status_code=422, detail="invalid payload")

    sender_ts = _parse_sender_ts(payload.updated_at)
    event_type = "pin.upserted" if payload.active else "pin.removed"
    if db.query(BridgeEvent).filter(BridgeEvent.event_id == payload.eventId).first():
        return _trace_result("localloop-pin", event_type, payload.eventId, sender_ts,
                             {"ok": True, "duplicate": True})

    pin = db.query(LocalLoopPin).filter(LocalLoopPin.pin_id == payload.pin_id).first()
    stale = (pin is not None and sender_ts is not None
             and pin.source_updated_at is not None
             and sender_ts < pin.source_updated_at)
    if pin is None and not payload.active:
        # A removal for a pin Looper never saw: nothing to deactivate. The
        # event is still recorded so the sender's retries get their 200.
        result = _record_event_and_commit(db, payload.eventId, event_type, raw)
        return _trace_result("localloop-pin", event_type, payload.eventId, sender_ts, result)
    if pin is None:
        pin = LocalLoopPin(pin_id=payload.pin_id, lat=payload.lat, lng=payload.lng,
                           category=payload.category, title=payload.title)
        db.add(pin)
    if not stale:
        if payload.active:
            # pin.removed may carry only the id; keep the last known content.
            pin.category = payload.category
            pin.subcategory = payload.subcategory
            pin.title = payload.title
            pin.summary = payload.summary
            pin.locality = payload.locality
            pin.place_name = payload.place_name
            pin.po_box = payload.po_box
            pin.lat = payload.lat
            pin.lng = payload.lng
            pin.hybrid_card_id = payload.hybrid_card_id
            pin.business_name = payload.business_name
            pin.public_url = payload.public_url
            pin.expires_at = _parse_sender_ts(payload.expires_at)
        pin.active = payload.active  # pin.removed => False; row kept
        if sender_ts:
            pin.source_updated_at = sender_ts

    result = _record_event_and_commit(db, payload.eventId, event_type, raw, stale=stale)
    if not result.get("duplicate") and not stale:
        background_tasks.add_task(
            _brain_sync_pin,
            pin.pin_id, pin.category, pin.title or "", pin.lat, pin.lng,
            bool(pin.active), pin.hybrid_card_id, pin.po_box, pin.locality,
        )
    return _trace_result("localloop-pin", event_type, payload.eventId, sender_ts, result)


@router.post("/hybridcard-listing")
async def ingest_hybridcard_listing(request: Request, db: Session = Depends(get_db)):
    """Receiver for HybridCard jobs, rentals and gift cards (looper#273).

    Same envelope as the deal and card receivers. Stores only; /api/search
    shows active jobs and gift cards, which never touch business ranking.
    """
    raw = await _verified_raw_body(request, "hybridcard-listing")
    try:
        payload = HybridCardListingPayload.model_validate_json(raw)
    except ValidationError:
        emit_bridge(receiver="hybridcard-listing", outcome="invalid_payload")
        raise HTTPException(status_code=422, detail="invalid payload")

    sender_ts = _parse_sender_ts(payload.updated_at)
    event_type = "listing.upserted" if payload.active else "listing.removed"
    if db.query(BridgeEvent).filter(BridgeEvent.event_id == payload.eventId).first():
        return _trace_result("hybridcard-listing", event_type, payload.eventId, sender_ts,
                             {"ok": True, "duplicate": True})

    listing, key, fallback_key = find_listing(db, payload)
    stale = (listing is not None and sender_ts is not None
             and listing.source_updated_at is not None
             and sender_ts < listing.source_updated_at)
    if listing is None:
        # Also for a removal: the inactive row makes a late, older upsert stale
        # instead of bringing a closed listing back.
        listing = HybridCardListing(pre_id_key=fallback_key)
        db.add(listing)
    if not stale:
        listing.listing_key = key
        listing.listing_id = payload.listing_id or listing.listing_id
        listing.kind = payload.event_kind
        listing.hybrid_card_id = payload.hybrid_card_id
        listing.title = payload.title
        listing.category = payload.category
        listing.employment_type = payload.employment_type
        listing.rental_kind = payload.rental_kind
        listing.lat = payload.lat
        listing.lng = payload.lng
        listing.public_card_url = payload.public_card_url
        listing.active = payload.active  # withdrawn => False; row kept
        if sender_ts:
            listing.source_updated_at = sender_ts

    # Ledger the validated fields, not the raw body, so unknown fields
    # (possible personal data) are not stored.
    ledger = payload.model_dump_json(exclude_none=True).encode()
    result = _record_event_and_commit(db, payload.eventId, event_type, ledger, stale=stale)
    return _trace_result("hybridcard-listing", event_type, payload.eventId, sender_ts, result)


def _verify_status_signature(request: Request) -> None:
    """Same X-HC-* HMAC contract as POST ingest, over an empty body (looper#263)."""
    try:
        bridge_hmac.verify(b"", request.headers)
    except BridgeAuthError:
        emit_bridge(receiver="ingest-status", outcome="unauthorized")
        raise HTTPException(status_code=401, detail="invalid signature")


@router.get("/status")
def ingest_status(request: Request, db: Session = Depends(get_db)):
    """Read-only bridge cockpit (F4.3): last 20 events + counts by status
    and type. Operator-only — X-HC-* HMAC over an empty body; no payload
    bodies in the response, aggregate counts only."""
    _verify_status_signature(request)
    from sqlalchemy import func as sa_func

    recent = (db.query(BridgeEvent)
              .order_by(BridgeEvent.received_at.desc())
              .limit(20).all())
    by_status = dict(db.query(BridgeEvent.status, sa_func.count(BridgeEvent.id))
                     .group_by(BridgeEvent.status).all())
    by_type = dict(db.query(BridgeEvent.event_type, sa_func.count(BridgeEvent.id))
                   .group_by(BridgeEvent.event_type).all())
    active_deals = db.query(sa_func.count(Deal.id)).filter(Deal.active == True).scalar()
    card_businesses = (db.query(sa_func.count(Business.id))
                       .filter(Business.hybrid_card_id.is_not(None)).scalar())
    active_pins = db.query(sa_func.count(LocalLoopPin.id)).filter(LocalLoopPin.active == True).scalar()
    active_listings = (db.query(sa_func.count(HybridCardListing.id))
                       .filter(HybridCardListing.active == True).scalar())

    return {
        "counts": {
            "total_events": sum(by_status.values()),
            "by_status": by_status,
            "by_type": by_type,
            "active_deals": active_deals,
            "card_businesses": card_businesses,
            "active_pins": active_pins,
            "active_listings": active_listings,
        },
        "recent_events": [
            {
                "event_id": e.event_id,
                "event_type": e.event_type,
                "status": e.status,
                "received_at": e.received_at.isoformat() if e.received_at else None,
            }
            for e in recent
        ],
    }
