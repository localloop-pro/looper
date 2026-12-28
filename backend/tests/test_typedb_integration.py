"""Opt-in TypeDB acceptance tests for F2.1/F2.2/F2.3.

Normal backend CI does not require Docker. Run the real graph contract with:

    docker run -d --rm --name looper-typedb-test \
      -p 127.0.0.1:1729:1729 typedb/typedb:3.12.1
    pip install -r ../requirements-brain.txt
    RUN_TYPEDB_INTEGRATION=1 TYPEDB_ADDRESS=localhost:1729 \
      .venv/bin/python -m pytest -q tests/test_typedb_integration.py
"""
from __future__ import annotations

import importlib
import os
import uuid

import pytest

from tests.conftest import sample_deal_payload, signed_post
from models import Business


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_TYPEDB_INTEGRATION") != "1",
    reason="set RUN_TYPEDB_INTEGRATION=1 with a local TypeDB 3.x server",
)


@pytest.fixture()
def typedb_database(monkeypatch):
    from brain.client import open_driver

    host = os.getenv("TYPEDB_ADDRESS") or "localhost:1729"
    db_name = f"looper_test_{uuid.uuid4().hex}"
    monkeypatch.setenv("TYPEDB_ADDRESS", host)
    monkeypatch.setenv("TYPEDB_DB", db_name)
    monkeypatch.setenv("TYPEDB_ENABLED", "true")

    from brain import migrate as migrate_module
    from brain.seed_geo import seed
    from brain.seed_goes_with import seed as seed_goes_with

    migration_log = migrate_module._log_path(host, db_name)
    try:
        migrate_module.migrate(host, db_name)
        for _ in range(2):  # both seeders are safe to re-run
            seed(host, db_name)
            seed_goes_with(host, db_name)
        yield host, db_name
    finally:
        try:
            with open_driver(host) as driver:
                if driver.databases.contains(db_name):
                    driver.databases.get(db_name).delete()
        finally:
            migration_log.unlink(missing_ok=True)


def graph_rows(query, *names):
    from brain.client import read
    return read(query, *names)


@pytest.fixture()
def brain_sync(typedb_database):
    # sync.py reads its settings at import, as a fresh backend process does.
    import brain.sync
    return importlib.reload(brain.sync)


def _sync(brain_sync, card_id, **over):
    args = dict(name="A", category="café", lat=-33.8908, lng=151.2743, is_active=True)
    args.update(over)
    assert brain_sync.sync_business(card_id, **args) is True


def test_sync_updates_in_place_and_keeps_card_fields(brain_sync):
    tricky = 'Bob\'s "Best" \\ Café"; delete $b;'
    _sync(brain_sync, "c1", name="Old", slug="card-slug", archetype_id="food", sub_type="cafe")
    _sync(brain_sync, "c1", name=tricky, category="bakery", lat=-33.92, lng=151.255,
          is_active=False, skip_archetype=True)
    assert graph_rows(
        'match $b isa business_entity, has hybrid_card_id "c1", has name $n, has slug $s, '
        "has archetype_id $a, has is_active $i; "
        "located_in (contained: $b, container: $r); $r has name $rn; "
        "in_category (member: $b, category: $c); $c has category_name $cn;",
        "n", "s", "a", "i", "rn", "cn",
    ) == [(tricky, "card-slug", "food", False, "Coogee", "bakery")]


def test_leaving_the_seeded_area_removes_the_suburb(brain_sync):
    _sync(brain_sync, "c1")
    _sync(brain_sync, "c1", lat=0.0, lng=0.0)
    assert graph_rows('match $b has hybrid_card_id "c1"; '
                      "located_in (contained: $b, container: $s); $s has name $n;", "n") == []


def test_related_graph_matches_fallback(client, db, brain_sync, monkeypatch, tmp_path):
    from brain.full_sync import run_full_sync

    def add(name, category, lat, lng, **over):
        row = Business(name=name, category=category, lat=lat, lng=lng,
                       **{"is_active": True, **over})
        db.add(row)
        db.commit()
        return row.id

    source = add("Start Café", "café", -33.8908, 151.2743, hybrid_card_id="start")
    add("Same Suburb Bakery", "Bakery", -33.8910, 151.2750)
    add("Next Suburb Gym", "fitness", -33.8990, 151.2700, hybrid_card_id="gym")
    add("Another Café", "café", -33.8909, 151.2744)         # same kind: not a pair
    add("Plumber", "plumber", -33.8909, 151.2745)           # does not go with a café
    add("Closed Bakery", "bakery", -33.8911, 151.2746, is_active=False)
    add("Byron Bakery", "bakery", -28.6474, 153.6120)       # too far
    host, db_name = os.environ["TYPEDB_ADDRESS"], os.environ["TYPEDB_DB"]
    monkeypatch.setitem(__import__("sys").modules, "sync", brain_sync)
    assert run_full_sync(os.environ["LOOPER_DB_URL"], host, db_name) == 0

    monkeypatch.setenv("TYPEDB_ENABLED", "true")
    graph = client.get("/api/related", params={"business_id": source}).json()
    monkeypatch.setenv("TYPEDB_ENABLED", "false")
    fallback = client.get("/api/related", params={"business_id": source}).json()
    assert (graph.pop("engine"), fallback.pop("engine")) == ("graph", "fallback")
    assert graph == fallback
    assert [r["name"] for r in graph["results"]] == ["Same Suburb Bakery", "Next Suburb Gym"]


@pytest.mark.parametrize("category", [None, "café", "bakery", "vet", "nothing like this"])
def test_within_graph_matches_fallback_at_every_block(
    client, db, brain_sync, monkeypatch, category
):
    from brain import places
    from brain.full_sync import run_full_sync
    from tests.test_within import seed_places

    seed_places(db)
    monkeypatch.setitem(__import__("sys").modules, "sync", brain_sync)
    assert run_full_sync(os.environ["LOOPER_DB_URL"], os.environ["TYPEDB_ADDRESS"],
                         os.environ["TYPEDB_DB"]) == 0
    for _, name in places.parents():
        params = {"place": name, **({"category": category} if category else {})}
        monkeypatch.setenv("TYPEDB_ENABLED", "true")
        graph = client.get("/api/within", params=params).json()
        monkeypatch.setenv("TYPEDB_ENABLED", "false")
        fallback = client.get("/api/within", params=params).json()
        assert (graph.pop("engine"), fallback.pop("engine")) == ("graph", "fallback"), name
        assert graph == fallback, name


def test_ask_looper_answers_from_the_graph(client, db, brain_sync, monkeypatch, caplog):
    from brain.full_sync import run_full_sync
    from tests.test_within import seed_places

    seed_places(db)
    monkeypatch.setitem(__import__("sys").modules, "sync", brain_sync)
    assert run_full_sync(os.environ["LOOPER_DB_URL"], os.environ["TYPEDB_ADDRESS"],
                         os.environ["TYPEDB_DB"]) == 0
    monkeypatch.setenv("TYPEDB_ENABLED", "true")
    body = client.get("/api/search", params={
        "q": "bakeries café restaurant food", "ask": "any bakeries near Bondi?"}).json()
    assert [r["name"] for r in body["results"]] == ["Bronte Bakery"]
    assert body["found_in"] == [{"level": "council", "name": "Waverley Council"}]
    assert "graph engine failed" not in caplog.text


def test_related_falls_back_for_a_business_the_graph_lacks(client, db, typedb_database):
    row = Business(name="New Café", category="café", lat=-33.8908, lng=151.2743, is_active=True)
    db.add(row)
    db.add(Business(name="Bakery", category="bakery", lat=-33.8909, lng=151.2744, is_active=True))
    db.commit()
    body = client.get("/api/related", params={"business_id": row.id}).json()
    assert body["engine"] == "fallback"
    assert [r["name"] for r in body["results"]] == ["Bakery"]


def test_signed_ingest_syncs_business_and_graph_matches_fallback(
    client, db, typedb_database, monkeypatch
):
    host, db_name = typedb_database

    # sync.py snapshots its config at import time; reload after the fixture has
    # selected the isolated TypeDB database, just as a fresh backend process
    # reads its Coolify environment at startup.
    import brain.sync as brain_sync

    importlib.reload(brain_sync)

    # The ingest route imports `sync` from the brain directory for deployment
    # compatibility. Make that module resolve to the freshly configured copy.
    import sys

    monkeypatch.setitem(sys.modules, "sync", brain_sync)

    response = signed_post(
        client,
        "/api/ingest/hybridcard-deal",
        sample_deal_payload(
            eventId=f"evt-{uuid.uuid4()}",
            hybrid_card_id="typedb-card-1",
            deal_id="typedb-deal-1",
            business_name="TypeDB Bondi Cafe",
        ),
    )
    assert response.status_code == 200

    # Non-carded SQLite businesses are deliberately merged into the graph
    # result so enabling TypeDB cannot hide community listings.
    db.add(
        Business(
            name="Community Bondi Barber",
            category="café",
            suburb="Bondi",
            lat=-33.8910,
            lng=151.2745,
            is_active=True,
        )
    )
    db.commit()

    assert graph_rows(
        'match $b isa business_entity, has hybrid_card_id "typedb-card-1", has name $name; '
        "located_in (contained: $b, container: $s); $s has name $suburb;",
        "name", "suburb",
    ) == [("TypeDB Bondi Cafe", "Bondi Beach")]

    params = {"suburb": "Bondi", "radius_km": 5, "limit": 50}
    monkeypatch.setenv("TYPEDB_ENABLED", "false")
    fallback = client.get("/api/discover", params=params)
    monkeypatch.setenv("TYPEDB_ENABLED", "true")
    graph = client.get("/api/discover", params=params)

    assert fallback.status_code == graph.status_code == 200
    assert fallback.json()["engine"] == "fallback"
    assert graph.json()["engine"] == "graph"
    assert [r["name"] for r in graph.json()["results"]] == [
        r["name"] for r in fallback.json()["results"]
    ]


# ── LocalLoop map pins (004_community_pin.tql) ───────────────────────────────

def _pin(brain_sync, pin_id, **over):
    args = dict(category="News", title="Markets back Sunday", lat=-33.8908, lng=151.2743,
                is_active=True, po_box="BB-12", locality="Bondi Beach")
    args.update(over)
    assert brain_sync.sync_pin(pin_id, **args) is True


def _pin_block(pin_id):
    """(kind, name) of whatever the pin is located_in."""
    return graph_rows(
        f'match $p isa community_pin, has pin_id "{pin_id}"; '
        f"located_in (contained: $p, container: $c); $c isa! $kind, has name $n;",
        "kind", "n")


def test_pin_is_filed_in_its_po_box_block_inside_the_suburb(brain_sync):
    tricky = 'Sale "50%" \\ today"; delete $p;'
    _pin(brain_sync, "pin-1")
    _pin(brain_sync, "pin-1", title=tricky, category="Offers")  # update in place
    _pin(brain_sync, "pin-2")  # same block: it must not be created twice

    assert graph_rows('match $p isa community_pin, has pin_id "pin-1", has title $t, '
                      "has pin_category $c, has po_box $b, has is_active $a;",
                      "t", "c", "b", "a") == [(tricky, "Offers", "BB-12", True)]
    assert _pin_block("pin-1") == [("po_box_block", "BB-12")]
    assert graph_rows('match $b isa po_box_block, has slug "bondi-beach--bb-12"; '
                      "located_in (contained: $b, container: $s); $s isa suburb, has name $n;",
                      "n") == [("Bondi Beach",)]
    # Everything the block holds is reachable from the block.
    assert sorted(graph_rows('match $b isa po_box_block, has slug "bondi-beach--bb-12"; '
                             "located_in (contained: $p, container: $b); $p has pin_id $id;",
                             "id")) == [("pin-1",), ("pin-2",)]


def test_pin_without_a_block_files_in_the_suburb_and_moves_when_it_gets_one(brain_sync):
    _pin(brain_sync, "pin-3", po_box=None)
    assert _pin_block("pin-3") == [("suburb", "Bondi Beach")]
    _pin(brain_sync, "pin-3", po_box="BB-7")
    assert _pin_block("pin-3") == [("po_box_block", "BB-7")]
    _pin(brain_sync, "pin-3", is_active=False)  # taken off the map: kept, marked inactive
    assert graph_rows('match $p isa community_pin, has pin_id "pin-3", has is_active $a;',
                      "a") == [(False,)]


def test_the_same_label_in_two_suburbs_is_two_blocks(brain_sync):
    _pin(brain_sync, "pin-4", locality="Bondi Beach")
    _pin(brain_sync, "pin-5", locality="Coogee", lat=-33.9205, lng=151.2573)
    assert sorted(graph_rows('match $b isa po_box_block, has name "BB-12", has slug $s;', "s")) \
        == [("bondi-beach--bb-12",), ("coogee--bb-12",)]


def test_pin_links_to_the_business_that_posted_it_only_when_the_graph_has_it(brain_sync):
    poster = ('match $p isa community_pin, has pin_id "pin-6"; '
              "posted_by (post: $p, poster: $b); $b has hybrid_card_id $id;")
    _pin(brain_sync, "pin-6", hybrid_card_id="card-unknown")
    assert graph_rows(poster, "id") == []
    _sync(brain_sync, "card-9", name="Bondi Cafe")
    _pin(brain_sync, "pin-6", hybrid_card_id="card-9")
    assert graph_rows(poster, "id") == [("card-9",)]
    _pin(brain_sync, "pin-6", hybrid_card_id=None)
    assert graph_rows(poster, "id") == []


def test_pin_outside_the_seeded_area_is_stored_without_a_block(brain_sync):
    _pin(brain_sync, "pin-7", locality="Perth", lat=-31.95, lng=115.86)
    assert graph_rows('match $p isa community_pin, has pin_id "pin-7", has title $t;', "t")
    assert _pin_block("pin-7") == []


def test_signed_map_post_reaches_the_graph_and_leaves_it_marked_inactive(
    client, typedb_database, monkeypatch
):
    """The whole path: the map's signed event → the receiver → the PO Box block."""
    import sys
    import brain.sync as brain_sync

    importlib.reload(brain_sync)
    monkeypatch.setitem(sys.modules, "sync", brain_sync)
    monkeypatch.setenv("LOCALLOOP_INGEST_SECRET", "localloop-test-secret")
    monkeypatch.setenv("LOCALLOOP_KEY_IDS", "ll-1")
    pin_id = "6f1c2b3a-0000-4000-8000-00000000e2e0"

    def send(**fields):
        payload = {"source": "localloop", "eventId": f"evt-{uuid.uuid4()}", "pin_id": pin_id,
                   **fields}
        return signed_post(client, "/api/ingest/localloop-pin", payload,
                           secret="localloop-test-secret", key_id="ll-1")

    assert send(category="News", title="Markets back Sunday", locality="Bondi Beach",
                po_box="BB-12", lat=-33.8908, lng=151.2748, active=True,
                updated_at="2026-12-19T00:00:00.000Z").status_code == 200
    assert _pin_block(pin_id) == [("po_box_block", "BB-12")]
    assert graph_rows(f'match $p isa community_pin, has pin_id "{pin_id}", has is_active $a;',
                      "a") == [(True,)]

    assert send(active=False, updated_at="2026-12-20T00:00:00.000Z").status_code == 200
    assert graph_rows(f'match $p isa community_pin, has pin_id "{pin_id}", has is_active $a, '
                      "has title $t;", "a", "t") == [(False, "Markets back Sunday")]


def test_labels_that_differ_in_one_character_are_two_blocks(brain_sync):
    """Codex review of PR 290: "BB 12" was filed in the "BB-12" block."""
    _pin(brain_sync, "pin-a", po_box="BB-12")
    _pin(brain_sync, "pin-b", po_box="BB 12")
    assert _pin_block("pin-a") == [("po_box_block", "BB-12")]
    assert _pin_block("pin-b") == [("po_box_block", "BB 12")]


def test_nightly_sync_repairs_a_post_the_graph_missed(db, brain_sync, monkeypatch):
    """A removal whose graph write failed leaves the post active in the graph
    until the nightly full sync writes the stored row again."""
    from brain.full_sync import run_full_sync
    from models import LocalLoopPin

    _pin(brain_sync, "pin-late")  # the graph still says it is on the map
    db.add(LocalLoopPin(pin_id="pin-late", category="News", title="Markets back Sunday",
                        lat=-33.8908, lng=151.2743, po_box="BB-12", locality="Bondi Beach",
                        active=False))
    db.add(LocalLoopPin(pin_id="pin-never-seen", category="", title="", lat=0.0, lng=0.0,
                        active=False))  # removal that arrived first: not a graph post
    db.commit()
    monkeypatch.setitem(__import__("sys").modules, "sync", brain_sync)
    assert not run_full_sync(os.environ["LOOPER_DB_URL"], os.environ["TYPEDB_ADDRESS"],
                             os.environ["TYPEDB_DB"])
    assert graph_rows('match $p isa community_pin, has pin_id "pin-late", has is_active $a;',
                      "a") == [(False,)]
    assert graph_rows('match $p isa community_pin, has pin_id "pin-never-seen"; '
                      "$p has pin_id $id;", "id") == []


def test_an_older_state_never_overwrites_a_newer_one_in_the_graph(brain_sync):
    """Codex second read: the nightly sync read an active post, the post was
    removed, then the sync wrote the older active state back."""
    active = 'match $p isa community_pin, has pin_id "pin-race", has is_active $a;'
    _pin(brain_sync, "pin-race", updated_at="2026-12-20T01:00:00.000001Z")
    _pin(brain_sync, "pin-race", is_active=False, updated_at="2026-12-20T01:00:00.000002Z")
    _pin(brain_sync, "pin-race", updated_at="2026-12-20 01:00:00.000001")  # the slow writer
    assert graph_rows(active, "a") == [(False,)]
    _pin(brain_sync, "pin-race", updated_at="2026-12-20T01:00:00.000003Z")  # re-approved later
    assert graph_rows(active, "a") == [(True,)]
    assert graph_rows('match $p isa community_pin, has pin_id "pin-race", '
                      "has pin_updated_at $u;", "u") == [("2026-12-20T01:00:00.000003",)]


def test_a_state_with_no_clock_never_replaces_one_that_has_a_clock(brain_sync):
    """Codex third read: an old row with no updated_at reactivated a removed post."""
    active = 'match $p isa community_pin, has pin_id "pin-null", has is_active $a;'
    _pin(brain_sync, "pin-null", is_active=False, updated_at="2026-12-20T01:00:00.000002Z")
    _pin(brain_sync, "pin-null", is_active=True, updated_at=None)
    assert graph_rows(active, "a") == [(False,)]


def test_zone_markers_link_to_their_own_suburb(typedb_database):
    from brain import sync_zones

    def row(marker_id, name, members, **over):
        return {"marker_id": marker_id, "name": name, "postcode": "2026", "lat": -33.89, "lng": 151.27,
                "stats_source": "database",
                "totals": {"members": members, "services": 0, "deals": 1, "activities": 2}, **over}

    rows = [row("m-bondi", "Bondi", 1), row("m-beach", "Bondi Beach", 2), row("m-tama", "Tamarama", 3)]
    linked = ("match $z isa zone_marker, has marker_id $id, has member_total $n; $s isa suburb, has name $s_name; "
              "located_in (contained: $z, container: $s);")
    for _ in range(2):  # safe to re-run
        assert sync_zones.sync(sync_zones.parse({"zones": rows})) == 0
    assert sorted(graph_rows(linked, "id", "s_name", "n")) == [
        ("m-beach", "Bondi Beach", 2), ("m-bondi", "Bondi", 1), ("m-tama", "Tamarama", 3)]
    # A total that stops being counted becomes unknown, and a removed marker is switched off.
    assert sync_zones.sync(sync_zones.parse({"zones": [row("m-bondi", "Bondi", 1, stats_source=None), rows[1]]})) == 1
    assert sorted(graph_rows(linked, "id", "n")) == [("m-beach", 2), ("m-tama", 3)]
    assert graph_rows("match $z isa zone_marker, has marker_id $id, has is_active false;", "id") == [("m-tama",)]
