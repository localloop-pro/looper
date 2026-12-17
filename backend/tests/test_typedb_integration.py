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
