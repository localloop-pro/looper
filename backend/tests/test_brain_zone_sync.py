"""brain/sync_zones.py — reading the zone list. The graph half is in
test_typedb_integration.py, which needs a TypeDB server."""
import pathlib

import pytest

from brain import sync_zones


def row(marker_id, name, postcode="2026", **over):
    return {"marker_id": marker_id, "name": name, "postcode": postcode, "lat": -33.89, "lng": 151.27, "live": True,
            "stats_source": "database", "totals": {"members": 5, "services": 4, "deals": 3, "activities": 0}, **over}


def test_the_five_published_zones_each_get_their_own_place():
    zones = sync_zones.parse({"zones": [
        row("m1", "Bondi Junction", "2022"), row("m2", "Bondi Beach"), row("m3", "Rose Bay", "2029"),
        row("m4", "Tamarama"), row("m5", "Bondi")]})
    assert [(z["marker_id"], z["place"]) for z in zones] == [
        ("m1", "bondi-junction"), ("m2", "bondi-beach"), ("m3", "rose-bay"), ("m4", "tamarama"), ("m5", "bondi")]


def test_counted_zero_is_zero_and_missing_is_unknown():
    counted, uncounted, partial = sync_zones.parse({"zones": [
        row("a", "Bondi"), row("b", "Tamarama", stats_source=None),
        row("c", "Bondi Beach", totals={"members": 2, "services": "4", "deals": -1, "activities": True})]})
    assert counted["totals"] == {"member_total": 5, "service_total": 4, "offer_total": 3, "activity_total": 0}
    assert set(uncounted["totals"].values()) == {None}
    assert partial["totals"] == {"member_total": 2, "service_total": None, "offer_total": None, "activity_total": None}


def test_a_place_looper_does_not_hold_is_reported_not_guessed():
    zone, = sync_zones.parse({"zones": [row("x", "Bondi Heights")]})
    assert zone["place"] is None


@pytest.mark.parametrize("body", [{}, [], {"zones": None}, {"zones": [row("", "Bondi")]}, {"zones": [row("a", "Bondi", lat=None)]}])
def test_a_broken_list_stops_the_sync(body):
    with pytest.raises(ValueError):
        sync_zones.parse(body)


def test_an_empty_list_never_switches_every_zone_off():
    pytest.importorskip("typedb.driver")
    with pytest.raises(ValueError):
        sync_zones.sync([])


def test_only_https_is_read():
    with pytest.raises(ValueError):
        sync_zones.fetch("http://example.com/api/zones/clusters")


def test_schema_file_declares_the_marker():
    tql = (pathlib.Path(sync_zones.__file__).parent / "schema" / "006_zone_marker.tql").read_text()
    assert "entity zone_marker" in tql and "owns marker_id @key" in tql
