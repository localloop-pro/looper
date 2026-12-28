"""GET /api/search?ask=…: Ask Looper's own words pick the place and the thing.
`q` is what the voice router really sends next to them."""
import pytest

from services import blocks, edge_boundary
from tests.test_within import seed_places

BONDI = {"lat": -33.8915, "lng": 151.2743, "radius_km": 3}


@pytest.fixture()
def ask(client, db):
    seed_places(db)

    def _ask(words, q="bakeries café restaurant food", **params):
        response = client.get("/api/search", params={"q": q, "ask": words, **BONDI, **params})
        assert response.status_code == 200
        body = response.json()
        return ([r["name"] for r in body["results"]],
                [b["name"] for b in body.get("found_in", [])], body)
    return _ask


@pytest.mark.parametrize(("words", "names", "found_in"), [
    ("any bakeries near Bondi?", ["Bronte Bakery"], ["Waverley Council"]),
    ("hey Looper, what's a good café in Bondi", ["Bondi Café"], ["Bondi"]),
    ("gyms in Waverley Council", ["Coogee Gym"], ["Sydney"]),
    ("is there a vet in Paddington", ["Paddo Vet"], ["Paddington"]),
    ("shops in Bondi NSW", ["Byron Surf"], ["NSW"]),
    ("bakery in Australia", ["Bronte Bakery"], ["Australia"]),
])
def test_answers_from_the_nearest_block_that_has_one(ask, words, names, found_in):
    results, where, body = ask(words)
    assert (results, where) == (names, found_in)
    assert found_in[0] in body["message"]
    assert "best" not in body["message"].lower().replace("best match first", "")


def test_distance_is_from_the_suburb_asked_about_not_the_map(ask):
    _, _, body = ask("bakeries near Bondi", lat=-28.6474, lng=153.6120)
    assert body["results"][0]["distance_km"] == 1.7


@pytest.mark.parametrize("words", [
    "any bakeries",                       # no place
    "what's in Bondi",                    # no thing
    "bakeries within 2 km of Bondi",      # a distance was given
    "bakeries in Bondi or Coogee",        # two places
    "unicorns in Bondi",                  # no answer anywhere
])
def test_otherwise_the_search_is_exactly_as_before(client, ask, words):
    _, _, body = ask(words)
    body.pop("area", None), body.pop("listings_url", None)  # the suburb's own page, additive
    assert body == client.get("/api/search", params={
        "q": "bakeries café restaurant food", **BONDI}).json()
    assert "place" not in body and "found_in" not in body


def test_far_off_business_is_not_offered_for_bondi(ask):
    names, where, _ = ask("dentist in Bondi", q="dentist")
    assert "Wollongong Dentist" not in names and "Brisbane Dentist" not in names
    assert where == []


def test_question_words_and_word_starts():
    q = blocks.read_question("Okay Looper, find me some hair places around Bondi Junction please")
    assert (q.block, q.subject) == (("suburb", "Bondi Junction"), "hair")
    assert not blocks.query_terms.group_matches(q.groups[0], "chair hire")
    assert blocks.read_question("cafes in Randwick council").block == (
        "council", "Randwick City Council")


def test_two_different_questions_never_share_a_cached_answer():
    assert "ask" in edge_boundary.CACHEABLE_PARAMS["/api/search"]


def test_overlong_words_are_refused(client, db):
    assert client.get("/api/search", params={"q": "x", "ask": "a" * 201}).status_code == 422
