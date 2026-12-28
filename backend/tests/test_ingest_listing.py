"""HybridCard jobs, rentals and gift cards: POST /api/ingest/hybridcard-listing
(looper#273). Same envelope rules as the deal and card receivers."""
import json

import pytest

from models import BridgeEvent, Business, HybridCardListing
from tests.conftest import signed_get, signed_post

PATH = "/api/ingest/hybridcard-listing"


def listing(**overrides) -> dict:
    payload = {
        "source": "hybridcard",
        "event_kind": "job",
        "eventId": "l-1",
        "hybrid_card_id": "card-abc123",
        "title": "Weekend barista",
        "category": "Hospitality",
        "lat": -33.8908,
        "lng": 151.2748,
        "public_card_url": "https://hybridcard.ai/c/bondi-cafe/listings",
        "active": True,
        "updated_at": "2026-12-20T00:00:00.000Z",
        "rank_boost": False,
    }
    payload.update(overrides)
    return payload


def send(client, **overrides):
    return signed_post(client, PATH, listing(**overrides))


@pytest.mark.parametrize("kwargs", [
    {"secret": "wrong-secret"},
    {"tamper": True},
    {"ts_offset_ms": -360_000},
    {"key_id": "hc-9"},
    {"drop_headers": ("X-HC-Signature",)},
])
def test_bad_signature_is_401(client, db, kwargs):
    assert signed_post(client, PATH, listing(), **kwargs).status_code == 401
    assert db.query(HybridCardListing).count() == 0


def test_oversized_body_is_413(client, db):
    assert send(client, padding="x" * (65 * 1024)).status_code == 413


@pytest.mark.parametrize("kind", ["job", "rental", "giftcard"])
def test_upsert_stores_listing_and_ledger(client, db, kind):
    resp = send(client, event_kind=kind)
    assert (resp.status_code, resp.json()) == (200, {"ok": True, "duplicate": False})
    row = db.query(HybridCardListing).one()
    assert (row.kind, row.title, row.category, row.lat, row.active) == \
        (kind, "Weekend barista", "Hospitality", -33.8908, True)
    assert db.query(BridgeEvent).one().event_type == "listing.upserted"


def test_replay_is_idempotent(client, db):
    send(client)
    assert send(client, active=False).json() == {"ok": True, "duplicate": True}
    assert db.query(HybridCardListing).one().active is True
    assert db.query(BridgeEvent).count() == 1


def test_removed_deactivates_and_keeps_row(client, db):
    send(client)
    assert send(client, eventId="l-2", active=False,
                updated_at="2026-12-21T00:00:00.000Z").status_code == 200
    assert db.query(HybridCardListing).one().active is False
    assert db.query(BridgeEvent).filter_by(event_id="l-2").one().event_type == "listing.removed"


def test_late_upsert_cannot_reopen_a_closed_listing(client, db):
    """The removal lands first; the older upsert is a retry that arrives after."""
    send(client, eventId="l-2", active=False, updated_at="2026-12-21T00:00:00.000Z")
    assert send(client).json() == {"ok": True, "duplicate": False, "stale": True}
    assert db.query(HybridCardListing).one().active is False
    assert db.query(BridgeEvent).filter_by(event_id="l-1").one().status == "stale_skipped"


def test_rename_without_listing_id_retires_the_old_title(client, db):
    """updateJob() sends active:false for the old title, then the new one."""
    send(client)
    send(client, eventId="l-2", active=False, updated_at="2026-12-21T00:00:00.000Z")
    send(client, eventId="l-3", title="Head barista", updated_at="2026-12-21T00:00:00.001Z")
    active = [r.title for r in db.query(HybridCardListing).filter_by(active=True)]
    assert active == ["Head barista"]


@pytest.mark.parametrize("other", [
    {"hybrid_card_id": "card-other"}, {"event_kind": "rental"},
    {"title": "Chef"}, {"category": "Kitchen"},
])
def test_closing_one_listing_leaves_different_listings_alone(client, db, other):
    send(client)
    send(client, eventId="l-2", **other)
    send(client, eventId="l-3", active=False, updated_at="2026-12-21T00:00:00.000Z")
    assert db.query(HybridCardListing).filter_by(active=True).count() == 1


def test_same_title_without_listing_id_is_one_listing_known_limit(client, db):
    """Pins the documented limitation, so a change to it is a decision."""
    send(client)
    send(client, eventId="l-2")
    assert db.query(HybridCardListing).count() == 1


def test_listing_id_separates_same_title_and_survives_rename(client, db):
    send(client, listing_id="job-a")
    send(client, eventId="l-2", listing_id="job-b")
    assert db.query(HybridCardListing).count() == 2
    send(client, eventId="l-3", listing_id="job-a", title="Head barista",
         updated_at="2026-12-21T00:00:00.000Z")
    assert db.query(HybridCardListing).count() == 2
    assert db.query(HybridCardListing).filter_by(listing_id="job-a").one().title == "Head barista"
    assert db.query(HybridCardListing).filter_by(listing_id="job-b").one().title == "Weekend barista"


def test_first_event_with_listing_id_takes_over_the_old_row(client, db):
    send(client)
    send(client, eventId="l-2", listing_id="job-a", active=False,
         updated_at="2026-12-21T00:00:00.000Z")
    row = db.query(HybridCardListing).one()
    assert (row.listing_id, row.active) == ("job-a", False)


@pytest.mark.parametrize("had_old_row", [True, False])
def test_late_event_without_listing_id_cannot_reopen_a_closed_listing(client, db, had_old_row):
    if had_old_row:
        send(client)
    send(client, eventId="l-2", listing_id="job-a", updated_at="2026-12-21T00:00:00.000Z")
    send(client, eventId="l-3", listing_id="job-a", title="Head barista", active=False,
         updated_at="2026-12-22T00:00:00.000Z")
    late = send(client, eventId="l-4", updated_at="2026-12-20T12:00:00.000Z")
    assert late.json()["stale"] is True
    row = db.query(HybridCardListing).one()
    assert (row.listing_id, row.title, row.active) == ("job-a", "Head barista", False)


def test_new_listing_id_with_a_reused_title_is_its_own_listing(client, db):
    send(client)
    send(client, eventId="l-2", listing_id="job-a", updated_at="2026-12-21T00:00:00.000Z")
    send(client, eventId="l-3", listing_id="job-b", updated_at="2026-12-22T00:00:00.000Z")
    assert {r.listing_id for r in db.query(HybridCardListing).all()} == {"job-a", "job-b"}


@pytest.mark.parametrize("bad", [
    {"rank_boost": True}, {"event_kind": "event"}, {"source": "other"},
    {"title": ""}, {"hybrid_card_id": ""}, {"eventId": ""}, {"lat": 91}, {"active": None},
])
def test_invalid_payload_is_422_and_not_burned(client, db, bad):
    assert send(client, **bad).status_code == 422
    assert db.query(BridgeEvent).count() == 0
    assert db.query(HybridCardListing).count() == 0


def test_personal_data_is_never_stored(client, db):
    assert send(client, contact_name="Jo Citizen", phone="0400000000",
                applicant={"email": "jo@example.com"}).status_code == 200
    stored = db.query(BridgeEvent).one().payload
    assert "Jo Citizen" not in stored and "0400000000" not in stored and "jo@" not in stored
    assert json.loads(stored)["title"] == "Weekend barista"


def test_listing_never_creates_a_business_or_a_search_result(client, db):
    send(client)
    assert db.query(Business).count() == 0
    body = client.get("/api/search", params={"q": "weekend barista"}).json()
    assert (body["results"], body["pins"]) == ([], [])


def test_status_cockpit_counts_active_listings(client, db):
    send(client)
    send(client, eventId="l-2", title="Chef", active=False)
    counts = signed_get(client, "/api/ingest/status").json()["counts"]
    assert counts["active_listings"] == 1
    assert counts["by_type"] == {"listing.upserted": 1, "listing.removed": 1}
