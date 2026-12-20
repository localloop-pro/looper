"""LocalLoop map → Looper pin feed — POST /api/ingest/localloop-pin.

The map sends every pin that reaches or leaves the public map so Looper
knows what each block holds. Same envelope rules as the HybridCard
receivers (HMAC over raw body, idempotent on eventId, updated_at orders
retries, active=false deactivates and never deletes).
"""
import os
import sys

import pytest

from models import BridgeEvent, LocalLoopPin
from tests.conftest import signed_post

PATH = "/api/ingest/localloop-pin"
LL_SECRET = "localloop-test-secret"


@pytest.fixture(autouse=True)
def _localloop_keys(monkeypatch):
    monkeypatch.setenv("LOCALLOOP_INGEST_SECRET", LL_SECRET)
    monkeypatch.setenv("LOCALLOOP_KEY_IDS", "ll-1")


def sample_pin_payload(**overrides) -> dict:
    payload = {
        "source": "localloop",
        "eventId": "pin-evt-1",
        "pin_id": "6f1c2b3a-0000-4000-8000-000000000001",
        "category": "News",
        "subcategory": "Community",
        "title": "Bondi markets back this Sunday",
        "summary": "The beachfront markets return to the grass at 8am.",
        "locality": "Bondi Beach",
        "place_name": "Bondi Pavilion",
        "po_box": "BB-12",
        "lat": -33.8908,
        "lng": 151.2748,
        "hybrid_card_id": None,
        "business_name": None,
        "public_url": "https://localloop.ai/?pin=6f1c2b3a-0000-4000-8000-000000000001",
        "expires_at": "2099-01-01T00:00:00.000Z",
        "active": True,
        "updated_at": "2026-12-19T00:00:00.000Z",
    }
    payload.update(overrides)
    return payload


def post(client, payload, **kwargs):
    kwargs.setdefault("secret", LL_SECRET)
    kwargs.setdefault("key_id", "ll-1")
    return signed_post(client, PATH, payload, **kwargs)


@pytest.mark.parametrize("kwargs", [
    {"secret": "wrong-secret"},
    {"tamper": True},
    {"ts_offset_ms": -360_000},
    {"ts_offset_ms": 360_000},
    {"key_id": "ll-9"},
    {"drop_headers": ("X-HC-Signature",)},
])
def test_hmac_matrix_rejected(client, db, kwargs):
    resp = post(client, sample_pin_payload(), **kwargs)
    assert resp.status_code == 401
    assert db.query(LocalLoopPin).count() == 0


def test_hybridcard_key_cannot_sign_pin_feed_with_localloop_secret(client, db):
    """hc-1 keeps HybridCard's secret; LocalLoop's secret under hc-1 is a mismatch."""
    resp = post(client, sample_pin_payload(), key_id="hc-1", secret=LL_SECRET)
    assert resp.status_code == 401


def test_hybridcard_sender_still_accepted_on_its_own_receiver(client, db):
    """Adding LocalLoop keys must not disturb the HybridCard receivers."""
    from tests.conftest import sample_deal_payload
    resp = signed_post(client, "/api/ingest/hybridcard-deal", sample_deal_payload())
    assert resp.status_code == 200


def test_no_localloop_secret_means_no_localloop_key(client, db, monkeypatch):
    monkeypatch.delenv("LOCALLOOP_INGEST_SECRET")
    resp = post(client, sample_pin_payload())
    assert resp.status_code == 401


def test_pin_upserted_creates_row_and_ledger(client, db):
    resp = post(client, sample_pin_payload())
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "duplicate": False}
    pin = db.query(LocalLoopPin).filter(LocalLoopPin.pin_id == sample_pin_payload()["pin_id"]).one()
    assert pin.category == "News"
    assert pin.title == "Bondi markets back this Sunday"
    assert pin.locality == "Bondi Beach"
    assert pin.po_box == "BB-12"
    assert pin.active is True
    assert pin.expires_at.year == 2099
    assert pin.source_updated_at.isoformat() == "2026-12-19T00:00:00"
    event = db.query(BridgeEvent).filter(BridgeEvent.event_id == "pin-evt-1").one()
    assert event.event_type == "pin.upserted"
    assert event.status == "processed"


def test_duplicate_event_is_idempotent(client, db):
    assert post(client, sample_pin_payload()).status_code == 200
    resp = post(client, sample_pin_payload(title="changed after the fact"))
    assert resp.json() == {"ok": True, "duplicate": True}
    assert db.query(LocalLoopPin).one().title == "Bondi markets back this Sunday"
    assert db.query(BridgeEvent).count() == 1


def test_stale_retry_never_overwrites_newer_state(client, db):
    assert post(client, sample_pin_payload(eventId="e-new", title="Newest title",
                                           updated_at="2026-12-20T00:00:00.000Z")).status_code == 200
    resp = post(client, sample_pin_payload(eventId="e-old", title="Older title",
                                           updated_at="2026-12-19T00:00:00.000Z"))
    assert resp.json() == {"ok": True, "duplicate": False, "stale": True}
    assert db.query(LocalLoopPin).one().title == "Newest title"
    assert db.query(BridgeEvent).filter(BridgeEvent.event_id == "e-old").one().status == "stale_skipped"


def test_pin_removed_deactivates_and_keeps_row(client, db):
    assert post(client, sample_pin_payload()).status_code == 200
    resp = post(client, sample_pin_payload(eventId="e-2", active=False,
                                           updated_at="2026-12-21T00:00:00.000Z"))
    assert resp.status_code == 200
    pin = db.query(LocalLoopPin).one()
    assert pin.active is False
    assert db.query(BridgeEvent).filter(BridgeEvent.event_id == "e-2").one().event_type == "pin.removed"


def test_update_moves_pin_and_links_business(client, db):
    assert post(client, sample_pin_payload()).status_code == 200
    resp = post(client, sample_pin_payload(
        eventId="e-2", category="Offers", title="Two for one coffees", lat=-33.8915, lng=151.2743,
        hybrid_card_id="card-abc123", business_name="Bondi Cafe",
        updated_at="2026-12-21T00:00:00.000Z"))
    assert resp.status_code == 200
    pin = db.query(LocalLoopPin).one()
    assert (pin.category, pin.title, pin.lat, pin.hybrid_card_id, pin.business_name) == \
        ("Offers", "Two for one coffees", -33.8915, "card-abc123", "Bondi Cafe")


@pytest.mark.parametrize("bad", [
    {"lat": 91}, {"lng": "east"}, {"title": ""}, {"category": ""}, {"pin_id": ""},
    {"title": "x" * 201}, {"po_box": "x" * 13},
    {"title": None}, {"lat": None}, {"category": None},  # an active pin must be complete
])
def test_invalid_payload_is_422_and_not_burned(client, db, bad):
    resp = post(client, sample_pin_payload(**bad))
    assert resp.status_code == 422
    assert db.query(BridgeEvent).count() == 0
    assert db.query(LocalLoopPin).count() == 0


def test_unknown_fields_are_ignored(client, db):
    resp = post(client, sample_pin_payload(logo_url="https://x/y.png", advert={"plan": "boost"}))
    assert resp.status_code == 200


def test_brain_sync_is_called_with_block_facts(client, db, monkeypatch):
    import types
    calls = []
    fake = types.ModuleType("sync")
    fake.sync_pin = lambda **kwargs: calls.append(kwargs)
    monkeypatch.setitem(sys.modules, "sync", fake)
    assert post(client, sample_pin_payload(hybrid_card_id="card-abc123")).status_code == 200
    assert len(calls) == 1
    call = calls[0]
    assert call["pin_id"] == sample_pin_payload()["pin_id"]
    assert (call["category"], call["po_box"], call["locality"], call["is_active"]) == \
        ("News", "BB-12", "Bondi Beach", True)
    assert call["hybrid_card_id"] == "card-abc123"


def test_brain_sync_failure_never_breaks_ingest(client, db, monkeypatch, caplog):
    import types
    fake = types.ModuleType("sync")

    def boom(**kwargs):
        raise RuntimeError("secret detail about Bondi Pavilion")
    fake.sync_pin = boom
    monkeypatch.setitem(sys.modules, "sync", fake)
    with caplog.at_level("WARNING", logger="looper.ingest"):
        assert post(client, sample_pin_payload()).status_code == 200
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "ingest pin brain sync failed" in text
    assert "Bondi Pavilion" not in text


def test_ingest_routes_stay_out_of_public_docs(client):
    from main import app
    assert not [p for p in app.openapi()["paths"] if p.startswith("/api/ingest")]


def test_status_cockpit_counts_active_pins(client, db):
    from tests.conftest import signed_get
    assert post(client, sample_pin_payload()).status_code == 200
    assert post(client, sample_pin_payload(eventId="e-2", pin_id="other-pin", active=False)).status_code == 200
    resp = signed_get(client, "/api/ingest/status")
    assert resp.status_code == 200
    assert resp.json()["counts"]["active_pins"] == 1
    assert resp.json()["counts"]["by_type"] == {"pin.upserted": 1, "pin.removed": 1}


def test_removal_may_carry_only_the_id(client, db):
    assert post(client, sample_pin_payload()).status_code == 200
    resp = post(client, {"source": "localloop", "eventId": "e-rm", "pin_id": sample_pin_payload()["pin_id"],
                         "active": False, "updated_at": "2026-12-22T00:00:00.000Z"})
    assert resp.status_code == 200
    pin = db.query(LocalLoopPin).one()
    assert pin.active is False
    assert pin.title == "Bondi markets back this Sunday"  # last known content kept


def test_removal_of_unknown_pin_keeps_a_dated_empty_row(client, db):
    resp = post(client, {"source": "localloop", "eventId": "e-rm", "pin_id": "never-seen",
                         "active": False, "updated_at": "2026-12-21T00:00:00.000Z"})
    assert resp.json() == {"ok": True, "duplicate": False}
    pin = db.query(LocalLoopPin).one()
    assert (pin.active, pin.title) == (False, "")
    assert db.query(BridgeEvent).filter(BridgeEvent.event_id == "e-rm").one().event_type == "pin.removed"


def test_removal_that_arrives_first_stops_the_older_post_coming_back(client, db):
    """Codex review of PR 290: a removal overtook the (delayed) post itself."""
    pin_id = sample_pin_payload()["pin_id"]
    post(client, {"source": "localloop", "eventId": "e-rm-first", "pin_id": pin_id,
                  "active": False, "updated_at": "2026-12-21T00:00:00.000Z"})
    late = post(client, sample_pin_payload(eventId="e-late", updated_at="2026-12-19T00:00:00.000Z"))
    assert late.json().get("stale") is True
    db.expire_all()
    assert db.query(LocalLoopPin).one().active is False
    assert client.get("/api/search", params={"q": "news"}).json()["pins"] == []
    # a post made after the removal does come back
    post(client, sample_pin_payload(eventId="e-new", updated_at="2026-12-22T00:00:00.000Z"))
    db.expire_all()
    assert db.query(LocalLoopPin).one().active is True


@pytest.mark.parametrize("field,value", [
    ("updated_at", "invalid"), ("updated_at", None), ("updated_at", ""),
    ("expires_at", "2020-01-01T00:00:00Z "), ("expires_at", "soon"),
])
def test_unreadable_dates_are_refused(client, db, field, value):
    resp = post(client, sample_pin_payload(**{field: value}))
    assert resp.status_code == 422
    assert db.query(LocalLoopPin).count() == 0


def test_each_sender_key_only_opens_its_own_receiver(client, db, monkeypatch):
    """A valid LocalLoop signature must not reach a HybridCard receiver, nor
    a valid HybridCard signature the pin feed."""
    monkeypatch.setenv("HYBRIDCARD_INGEST_SECRET", "h" * 40)
    monkeypatch.setenv("HYBRIDCARD_KEY_IDS", "hc-1")
    for path in ("/api/ingest/hybridcard-deal", "/api/ingest/hybridcard-card"):
        assert signed_post(client, path, {"any": "body"}, secret=LL_SECRET,
                           key_id="ll-1").status_code == 401
    assert post(client, sample_pin_payload(), secret="h" * 40, key_id="hc-1").status_code == 401
    assert db.query(LocalLoopPin).count() == 0


def test_graph_is_written_from_the_current_row_and_again_on_a_retry(client, db, monkeypatch):
    """A late task for an older event, or a retry after a failed graph write,
    must send the pin's current state."""
    import sys, types
    from routes import ingest
    calls = []
    fake = types.ModuleType("sync")
    fake.sync_pin = lambda **kw: calls.append((kw["pin_id"], kw["is_active"]))
    monkeypatch.setitem(sys.modules, "sync", fake)
    pin_id = sample_pin_payload()["pin_id"]
    post(client, sample_pin_payload(eventId="e-on"))
    off = {"source": "localloop", "eventId": "e-off", "pin_id": pin_id, "active": False,
           "updated_at": "2026-12-20T00:00:00.000Z"}
    post(client, off)
    assert calls == [(pin_id, True), (pin_id, False)]
    ingest._brain_sync_pin(pin_id, db.get_bind())   # the older event's task, run late
    assert calls[-1] == (pin_id, False)
    assert post(client, off).json()["duplicate"] is True   # retry: graph written again
    assert calls[-1] == (pin_id, False) and len(calls) == 4

def test_localloop_secret_is_never_accepted_under_a_hybridcard_key_id(client, db, monkeypatch):
    """Codex second read: LOCALLOOP_KEY_IDS=hc-1 with HybridCard's secret unset
    let the LocalLoop secret sign as HybridCard."""
    from services import bridge_hmac
    monkeypatch.setenv("LOCALLOOP_KEY_IDS", "hc-1,ll-1")
    monkeypatch.delenv("HYBRIDCARD_INGEST_SECRET")
    assert bridge_hmac.load_keys() == {"ll-1": LL_SECRET}
    for path in ("/api/ingest/hybridcard-deal", "/api/ingest/hybridcard-card"):
        assert signed_post(client, path, {"any": "body"}, secret=LL_SECRET,
                           key_id="hc-1").status_code == 401


def test_graph_writes_never_wait_for_each_other(client, db, monkeypatch):
    """Found by running the platform sender against a live Looper: 40 events at
    once parked the server's worker threads behind the graph lock and the API
    froze. A second task must leave its pin id and return at once; the task
    already running writes that pin, from its row as it is then."""
    import sys, threading, time, types
    from routes import ingest
    pin_id = sample_pin_payload()["pin_id"]
    post(client, sample_pin_payload(eventId="e-on"))  # the row exists (graph disabled here)
    started, release, calls = threading.Event(), threading.Event(), []
    fake = types.ModuleType("sync")

    def slow_sync(**kw):
        calls.append(kw["is_active"])
        started.set()
        assert release.wait(10)
    fake.sync_pin = slow_sync
    monkeypatch.setitem(sys.modules, "sync", fake)
    bind = db.get_bind()
    first = threading.Thread(target=ingest._brain_sync_pin, args=(pin_id, bind))
    first.start()
    assert started.wait(10)
    post_removed = db.query(LocalLoopPin).filter(LocalLoopPin.pin_id == pin_id).one()
    post_removed.active = False
    db.commit()
    began = time.monotonic()
    ingest._brain_sync_pin(pin_id, bind)          # second task: must not wait
    ingest._brain_sync_pin("some-other-pin", bind)
    assert time.monotonic() - began < 1
    release.set()
    first.join(10)
    assert not first.is_alive()
    assert calls == [True, False]                 # the running task wrote the newer row too
    assert ingest._PIN_GRAPH_PENDING == {} and ingest._PIN_GRAPH_DRAINING is False
