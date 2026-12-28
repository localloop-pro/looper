"""GET /api/search carries nearby LocalLoop map posts (news, offers, ...)
beside the businesses — informational, never a ranking input."""
from datetime import datetime, timedelta, timezone

from models import Business, LocalLoopPin, Review, User


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def add_pin(db, pin_id, category, title, lat=-33.8908, lng=151.2748, **extra):
    pin = LocalLoopPin(pin_id=pin_id, category=category, title=title, lat=lat, lng=lng,
                       locality="Bondi Beach", active=True, **extra)
    db.add(pin)
    db.commit()
    return pin


def test_search_response_has_empty_pins_by_default(client, db):
    resp = client.get("/api/search", params={"q": "cafe"})
    assert resp.status_code == 200
    assert resp.json()["pins"] == []


def test_news_question_returns_news_pins_in_block(client, db):
    add_pin(db, "p-news", "News", "Markets back this Sunday", po_box="BB-12")
    add_pin(db, "p-offer", "Offers", "Two for one coffees")
    add_pin(db, "p-far", "News", "Far away news", lat=-33.70, lng=151.10)
    resp = client.get("/api/search", params={"q": "any news near here", "lat": -33.8915, "lng": 151.2743, "radius_km": 2})
    body = resp.json()
    assert [p["pin_id"] for p in body["pins"]] == ["p-news"]
    assert body["pins"][0]["po_box"] == "BB-12"
    assert body["pins"][0]["distance_km"] is not None
    assert body["results"] == []
    assert "news post" in body["message"]


def test_deals_word_maps_to_offers_category(client, db):
    add_pin(db, "p-offer", "Offers", "Two for one coffees")
    add_pin(db, "p-news", "News", "Markets back")
    resp = client.get("/api/search", params={"q": "any deals", "lat": -33.8915, "lng": 151.2743})
    assert [p["pin_id"] for p in resp.json()["pins"]] == ["p-offer"]


def test_subject_word_matches_pin_text(client, db):
    add_pin(db, "p-1", "News", "Surf club open day", summary="Free lessons on the sand")
    add_pin(db, "p-2", "News", "Council meeting")
    resp = client.get("/api/search", params={"q": "surf", "lat": -33.8915, "lng": 151.2743})
    assert [p["pin_id"] for p in resp.json()["pins"]] == ["p-1"]


def test_expired_inactive_and_out_of_radius_pins_are_left_out(client, db):
    add_pin(db, "p-live", "News", "Live one", expires_at=_now() + timedelta(days=1))
    add_pin(db, "p-expired", "News", "Expired one", expires_at=_now() - timedelta(minutes=1))
    gone = add_pin(db, "p-gone", "News", "Withdrawn one")
    gone.active = False
    db.commit()
    resp = client.get("/api/search", params={"q": "news", "lat": -33.8915, "lng": 151.2743, "radius_km": 1})
    assert [p["pin_id"] for p in resp.json()["pins"]] == ["p-live"]


def test_pins_sort_by_distance_then_newest(client, db):
    add_pin(db, "p-near-old", "News", "Near, older", lat=-33.8912, lng=151.2744,
            source_updated_at=_now() - timedelta(days=2))
    add_pin(db, "p-near-new", "News", "Near, newer", lat=-33.8912, lng=151.2744,
            source_updated_at=_now())
    add_pin(db, "p-farther", "News", "Farther", lat=-33.8950, lng=151.2800)
    resp = client.get("/api/search", params={"q": "news", "lat": -33.8915, "lng": 151.2743, "radius_km": 3})
    assert [p["pin_id"] for p in resp.json()["pins"]] == ["p-near-new", "p-near-old", "p-farther"]


def test_pins_never_change_business_ranking_or_message(client, db):
    biz = Business(name="Bondi Cafe", category="café", suburb="Bondi Beach", lat=-33.8908, lng=151.2748)
    db.add(biz)
    db.commit()
    add_pin(db, "p-offer", "Offers", "Two for one coffees", hybrid_card_id="card-1", business_name="Bondi Cafe")
    with_pin = client.get("/api/search", params={"q": "cafe", "lat": -33.8915, "lng": 151.2743}).json()
    db.query(LocalLoopPin).delete()
    db.commit()
    without = client.get("/api/search", params={"q": "cafe", "lat": -33.8915, "lng": 151.2743}).json()
    assert with_pin["results"] == without["results"]
    assert with_pin["message"] == without["message"]
    assert with_pin["pins"] == []  # "cafe" is neither a pin category nor pin text here


def test_category_param_selects_pin_category(client, db):
    add_pin(db, "p-job", "Job-Offers", "Barista wanted")
    resp = client.get("/api/search", params={"q": "bondi", "category": "Job-Offers", "lat": -33.8915, "lng": 151.2743})
    assert [p["pin_id"] for p in resp.json()["pins"]] == ["p-job"]


def test_named_place_without_position_keeps_other_places_out(client, db):
    """Codex review of PR 290: "news in Bondi" also returned Byron Bay posts."""
    add_pin(db, "p-bondi", "News", "Markets back this Sunday").locality = "Bondi"
    far = add_pin(db, "p-byron", "News", "Lighthouse walk reopens", lat=-28.64, lng=153.61)
    far.locality = "Byron Bay"
    db.commit()
    body = client.get("/api/search", params={"q": "news in Bondi"}).json()
    assert [p["pin_id"] for p in body["pins"]] == ["p-bondi"]


def test_a_venue_named_after_a_place_is_not_in_that_place(client, db):
    """Codex second read: "Bondi Pizza" in Byron Bay answered "news in Bondi"."""
    far = add_pin(db, "p-byron", "News", "New oven fired up", lat=-28.64, lng=153.61,
                  place_name="Bondi Pizza")
    far.locality = "Byron Bay"
    db.commit()
    assert client.get("/api/search", params={"q": "news in Bondi"}).json()["pins"] == []


def test_a_locality_with_punctuation_still_matches_its_place(client, db):
    """Codex third read: "Bondi Junction, NSW" was missed by "news in Bondi Junction"."""
    pin = add_pin(db, "p-bj", "News", "Station lift repaired", lat=-33.8915, lng=151.2477)
    pin.locality = "Bondi Junction, NSW"
    db.commit()
    body = client.get("/api/search", params={"q": "news in Bondi Junction"}).json()
    assert [p["pin_id"] for p in body["pins"]] == ["p-bj"]
