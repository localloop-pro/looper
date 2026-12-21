"""GET /api/within: places inside places. The TypeDB path is checked against
these same answers in test_typedb_integration.py."""
import pytest

from brain import places, sync
from models import Business


def seed_places(db):
    def add(name, category, lat, lng, **over):
        db.add(Business(name=name, category=category, lat=lat, lng=lng,
                        **{"is_active": True, **over}))

    add("Bondi Café", "café", -33.8915, 151.2743, suburb="Bondi")
    add("Beach Café", "café", -33.8908, 151.2743, suburb="Bondi Beach",
        hybrid_card_id="beach")
    add("Bronte Bakery", "bakery", -33.9036, 151.2630)
    add("Paddo Vet", "vet", -33.8840, 151.2260, suburb="Paddington")
    add("Coogee Gym", "fitness", -33.9200, 151.2550)
    add("Byron Surf", "shop", -28.6474, 153.6120)
    add("No Coords Plumber", "plumber", None, None, suburb="Redfern")
    add("Closed Dentist", "dentist", -33.8915, 151.2743, suburb="Bondi", is_active=False)
    add("Wollongong Dentist", "dentist", -34.4278, 150.8931)
    add("Brisbane Dentist", "dentist", -27.4610, 153.0000, suburb="Paddington")
    db.commit()


@pytest.fixture()
def ask(client, db):
    seed_places(db)

    def _ask(place, category=None):
        params = {"place": place, **({"category": category} if category else {})}
        response = client.get("/api/within", params=params)
        assert response.status_code == 200
        body = response.json()
        return (sorted(r["name"] for r in body["results"]),
                [b["name"] for b in body["found_in"]], body)
    return _ask


@pytest.mark.parametrize(("place", "names"), [
    ("Bondi", ["Bondi Café"]),
    ("bondi beach", ["Beach Café"]),
    ("Waverley Council", ["Beach Café", "Bondi Café", "Bronte Bakery"]),
    ("Woollahra Council", ["Paddo Vet"]),
    ("City of Sydney", ["No Coords Plumber", "Paddo Vet"]),
    ("Sydney", ["Beach Café", "Bondi Café", "Bronte Bakery", "Coogee Gym",
                "No Coords Plumber", "Paddo Vet"]),
    ("New South Wales", ["Beach Café", "Bondi Café", "Bronte Bakery", "Byron Surf",
                         "Coogee Gym", "No Coords Plumber", "Paddo Vet"]),
    ("Australia", ["Beach Café", "Bondi Café", "Bronte Bakery", "Byron Surf",
                   "Coogee Gym", "No Coords Plumber", "Paddo Vet"]),
])
def test_every_block_includes_everything_nested_inside(ask, place, names):
    found, _, body = ask(place)
    assert found == names
    assert body["widened"] is False


@pytest.mark.parametrize(("category", "name", "found_in"), [
    ("cafe", "Bondi Café", "Bondi"),
    ("bakery", "Bronte Bakery", "Waverley Council"),
    ("fitness", "Coogee Gym", "Sydney"),
    ("shop", "Byron Surf", "NSW"),
])
def test_looks_one_block_wider_until_there_is_an_answer(ask, category, name, found_in):
    names, where, body = ask("Bondi", category)
    assert (names, where) == ([name], [found_in])
    assert body["widened"] is (found_in != "Bondi")


def test_path_lists_the_blocks_and_a_suburb_in_two_councils(ask):
    _, _, body = ask("Paddington")
    assert [[b["name"] for b in step] for step in body["path"]] == [
        ["Paddington"], ["City of Sydney", "Woollahra Council"],
        ["Sydney"], ["NSW"], ["Australia"]]


def test_far_off_businesses_are_never_claimed_for_a_known_place(ask):
    names, where, body = ask("Bondi", "dentist")
    assert (names, where, body["total_results"]) == ([], [], 0)
    assert "best" not in body["message"].lower()


def test_unknown_place_is_404(client, db):
    assert client.get("/api/within", params={"place": "Atlantis"}).status_code == 404


def test_smallest_block_wins_a_shared_name():
    assert places.find("Waverley") == ("suburb", "Waverley")
    assert places.find(" waverley council ") == ("council", "Waverley Council")
    assert places.find(None) is None


def test_stated_suburb_beats_the_nearest_centre_only_when_close():
    assert sync.suburb_for("Bondi", -33.8908, 151.2743) == "Bondi"
    assert sync.suburb_for(None, -33.8908, 151.2743) == "Bondi Beach"
    assert sync.suburb_for("Paddington", -33.8908, 151.2743) == "Paddington"
    assert sync.suburb_for("Byron Bay", -33.8908, 151.2743) == "Bondi Beach"


def test_every_suburb_reaches_its_council_state_and_country():
    for block in places.parents():
        if block[0] == "suburb":
            assert {level for level, _ in places.above(block)} == {
                "council", "city", "state", "country"}
