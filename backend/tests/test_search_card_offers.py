"""Search results show the public offers on a business's HybridCard."""
import pytest

from models import Business, Review, User
from tests.conftest import sample_deal_payload, signed_post

NEAR = {"lat": -33.8908, "lng": 151.2748, "radius_km": 1}


def deal(client, **overrides):
    resp = signed_post(client, "/api/ingest/hybridcard-deal", sample_deal_payload(**overrides))
    assert resp.status_code == 200


def listing(client, **overrides):
    payload = {
        "source": "hybridcard", "event_kind": "job", "eventId": "l-1",
        "hybrid_card_id": "card-abc123", "title": "Weekend barista", "category": "Hospitality",
        "public_card_url": "https://hybridcard.ai/c/bondi-cafe/listings", "active": True,
        "updated_at": "2026-12-20T00:00:00.000Z", "rank_boost": False, **overrides}
    assert signed_post(client, "/api/ingest/hybridcard-listing", payload).status_code == 200


def search(client, q, **params):
    return client.get("/api/search", params={"q": q, **NEAR, **params}).json()["results"]


def offers(client, q="cafe"):
    return [(o["kind"], o["title"]) for o in search(client, q)[0]["offers"]]


def test_named_business_shows_its_deals_jobs_and_gift_cards(client, db):
    deal(client)
    listing(client)
    listing(client, eventId="l-2", event_kind="giftcard", title="$50 gift card")
    assert offers(client, "Bondi Cafe") == [
        ("deal", "30% off"), ("giftcard", "$50 gift card"), ("job", "Weekend barista")]
    assert search(client, "Bondi Cafe")[0]["offers"][0]["summary"] == "Lunch deal"


def test_asked_kind_comes_first(client, db):
    deal(client)
    listing(client)
    assert offers(client, "jobs")[0] == ("job", "Weekend barista")


def test_withdrawn_offers_disappear(client, db):
    """HybridCard sends active:false for paused, expired and VIP-only deals."""
    deal(client)
    listing(client)
    deal(client, eventId="evt-2", active=False, updated_at="2026-07-12T00:00:00.000Z")
    listing(client, eventId="l-2", active=False, updated_at="2026-12-21T00:00:00.000Z")
    assert offers(client) == []
    assert search(client, "deals offers") == []


def test_rentals_are_not_shown(client, db):
    """The sender never closes a rental, so it could be long gone."""
    deal(client)
    listing(client, event_kind="rental", title="Sunny room")
    assert offers(client) == [("deal", "30% off")]


def test_business_without_a_card_has_no_offers(client, db):
    db.add(Business(name="Plain Cafe", category="café", lat=NEAR["lat"], lng=NEAR["lng"]))
    db.commit()
    assert offers(client) == []


@pytest.mark.parametrize("q", ["deals offers", "any deals", "offers in Bondi",
                               "Any deals?", "deals today?", "any deals, around here?"])
def test_asking_for_deals_finds_the_card(client, db, q):
    deal(client)
    db.add(Business(name="Plain Cafe", category="café", lat=NEAR["lat"], lng=NEAR["lng"]))
    db.commit()
    assert [r["name"] for r in search(client, q)] == ["Bondi Cafe"]


def test_asking_for_jobs_finds_only_cards_with_a_job(client, db):
    deal(client)
    assert search(client, "jobs") == []
    listing(client)
    assert [r["name"] for r in search(client, "jobs")] == ["Bondi Cafe"]


def test_naming_a_thing_does_not_pull_in_every_deal(client, db):
    deal(client)
    assert search(client, "pizza deals offers") == []


def test_deals_respect_distance_and_unpublished_cards(client, db):
    deal(client)
    far = {"lat": -28.64, "lng": 153.61}
    assert search(client, "deals", **far) == []
    db.query(Business).update({"is_active": False})
    db.commit()
    assert search(client, "deals") == []


def test_reviews_order_the_deals_not_their_size(client, db):
    deal(client, discount_size=5)
    deal(client, eventId="evt-2", deal_id="deal-2", hybrid_card_id="card-2",
         business_name="Huge Discount Bar", discount_size=90)
    user = User(first_name="Tester", mobile_number="0400000099")
    db.add(user)
    db.flush()
    cafe = db.query(Business).filter_by(name="Bondi Cafe").one()
    db.add(Review(business_id=cafe.id, user_id=user.id, rating=4, review_text="Lovely lunch spot."))
    db.commit()
    assert [r["name"] for r in search(client, "deals")] == ["Bondi Cafe", "Huge Discount Bar"]
