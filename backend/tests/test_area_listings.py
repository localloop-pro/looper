"""Each block has its own listings: Looper answers from exactly the suburb named."""
import pytest

from models import LocalLoopPin
from services import blocks, map_pins

BONDI = {"lat": -33.8915, "lng": 151.2743, "radius_km": 3}


@pytest.fixture()
def titles(client, db):
    for i, (title, category, locality, active) in enumerate([
        ("Beach markets", "News", "Bondi Beach", True),
        ("Half price coffee", "Offers", "Bondi", True),
        ("Street fair", "News", "Bondi NSW 2026", True),
        ("Clifftop yoga", "Events", "Tamarama", True),
        ("Old offer", "Offers", "Tamarama", False),
    ]):
        db.add(LocalLoopPin(pin_id=f"p{i}", title=title, category=category, locality=locality,
                            active=active, lat=-33.8915, lng=151.2743))
    db.commit()

    def _titles(ask, q="listings", **params):
        body = client.get("/api/search", params={"q": q, "ask": ask, **BONDI, **params}).json()
        return sorted(p["title"] for p in body["pins"]), body
    return _titles


@pytest.mark.parametrize(("ask", "q", "expected"), [
    ("what's on in Bondi?", "Bondi", ["Half price coffee", "Street fair"]),
    # q as web/jarvis/voice-command-router.js sends it.
    ("what's on in Bondi?", "what's on events", ["Half price coffee", "Street fair"]),
    ("what's happening in Bondi?", "news", ["Half price coffee", "Street fair"]),
    ("show me all listings in Bondi", "all listings", ["Half price coffee", "Street fair"]),
    ("show me everything in Bondi", "everything", ["Half price coffee", "Street fair"]),
    ("any offers in Bondi", "offers", ["Half price coffee"]),
    ("show me the listings in Bondi Beach", "listings", ["Beach markets"]),
    ("what is active in Tamarama", "active", ["Clifftop yoga"]),
    ("any news in Bondi", "news", ["Street fair"]),
    ("any news in Rose Bay", "news", []),
])
def test_only_the_named_block_answers(titles, ask, q, expected):
    assert titles(ask, q)[0] == expected


def test_the_answer_links_the_blocks_own_page(titles):
    _, body = titles("what's on in Bondi Beach")
    assert body["area"] == "Bondi Beach"
    assert body["listings_url"] == "https://localloop.ai/listings.html?place=Bondi%20Beach"


def test_a_far_block_is_answered_from_the_block_not_the_map_position(titles):
    assert titles("what's on in Tamarama", lat=-28.6474, lng=153.6120)[0] == ["Clifftop yoga"]


@pytest.mark.parametrize("ask", ["any news", "news in Bondi or Coogee", "news within 2 km of Bondi", "news in NSW"])
def test_no_single_block_no_area(titles, ask):
    _, body = titles(ask, "news")
    assert "area" not in body and "listings_url" not in body


def test_exact_boundaries():
    assert map_pins.in_suburb("Bondi NSW 2026", "Bondi")
    assert map_pins.in_suburb("1 Example St, Bondi", "Bondi")
    assert not map_pins.in_suburb("Bondi Beach", "Bondi")
    assert not map_pins.in_suburb("Bondi Junction NSW 2022", "Bondi")
    assert not map_pins.in_suburb(None, "Bondi")
    assert blocks.read_area("what's on in Bondi NSW") == ("Bondi", True)
