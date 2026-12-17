"""GET /api/related without a TypeDB server (the graph path is covered by
test_typedb_integration.py)."""
import sys
import types
from datetime import datetime, timedelta

import pytest

from brain import client as graph
from brain.categories import category_key, goes_with
from models import Business, Deal, Review, User


def _biz(db, name, category, lat=-33.8909, lng=151.2744, **over):
    row = Business(name=name, category=category, lat=lat, lng=lng,
                   **{"is_active": True, **over})
    db.add(row)
    db.commit()
    return row


def _get(client, biz, **params):
    return client.get("/api/related", params={"business_id": biz.id, **params})


def _names(response):
    assert response.status_code == 200
    return [r["name"] for r in response.json()["results"]]


def test_suggests_only_kinds_that_go_together_nearby(client, db):
    cafe = _biz(db, "Start", "Café")
    _biz(db, "Bakery", "bakery")
    _biz(db, "Other Café", "café")
    _biz(db, "Plumber", "plumber")
    _biz(db, "Closed", "bakery", is_active=False)
    _biz(db, "No Coords", "bakery", lat=None, lng=None)
    _biz(db, "Byron", "bakery", lat=-28.6474, lng=153.6120)
    body = _get(client, cafe)
    assert _names(body) == ["Bakery"]
    assert body.json()["engine"] == "fallback"


def test_ranking_is_reviews_then_recency_then_distance_never_discount(client, db):
    start = _biz(db, "Start", "café")
    near = _biz(db, "Near", "bakery")
    far_old = _biz(db, "Reviewed Old", "bakery", lat=-33.8990, lng=151.2700)
    far_new = _biz(db, "Reviewed New", "bakery", lat=-33.8995, lng=151.2700)
    user = User(first_name="T", mobile_number="test-only")
    db.add(user)
    db.commit()
    now = datetime(2026, 1, 10)
    for biz, when in ((far_old, now - timedelta(days=5)), (far_new, now)):
        db.add(Review(business_id=biz.id, user_id=user.id, rating=3,
                      review_text="ok", created_at=when))
    db.add(Deal(deal_id="d", business_id=near.id, title="90% off", discount_size=90))
    db.commit()
    body = _get(client, start)
    assert _names(body) == ["Reviewed New", "Reviewed Old", "Near"]
    assert "best" not in body.json()["message"].lower()


def test_limit_keeps_the_full_count(client, db):
    start = _biz(db, "Start", "café")
    for i in range(3):
        _biz(db, f"B{i}", "bakery")
    body = _get(client, start, limit=2).json()
    assert (len(body["results"]), body["total_results"]) == (2, 3)


@pytest.mark.parametrize("over", [{"category": "unheard of"}, {"lat": None, "lng": None}])
def test_nothing_to_suggest_is_an_empty_answer(client, db, over):
    start = _biz(db, "Start", **{"category": "café", **over})
    _biz(db, "Bakery", "bakery")
    assert _names(_get(client, start)) == []


def test_unknown_or_closed_business_is_404(client, db):
    closed = _biz(db, "Closed", "café", is_active=False)
    assert _get(client, closed).status_code == 404
    assert client.get("/api/related", params={"business_id": 999999}).status_code == 404


def test_typedb_failure_falls_back_and_is_not_retried_at_once(client, db, monkeypatch, caplog):
    start = _biz(db, "Start", "café")
    _biz(db, "Bakery", "bakery")
    calls = []

    def broken(*_a, **_k):
        calls.append(1)
        raise ConnectionError("secret-host password hunter2")

    driver = types.ModuleType("typedb.driver")
    driver.TransactionType = types.SimpleNamespace(READ="read")
    monkeypatch.setitem(sys.modules, "typedb", types.ModuleType("typedb"))
    monkeypatch.setitem(sys.modules, "typedb.driver", driver)
    monkeypatch.setattr(graph, "open_driver", broken)
    monkeypatch.setenv("TYPEDB_ENABLED", "true")
    for _ in range(2):
        body = _get(client, start)
        assert _names(body) == ["Bakery"]
        assert body.json()["engine"] == "fallback"
    assert len(calls) == 1
    assert "hunter2" not in caplog.text


def test_pairs_work_both_ways_and_ignore_accents():
    assert category_key(" Café ") == "cafe"
    pairs = goes_with()
    assert "bakery" in pairs["cafe"] and "cafe" in pairs["bakery"]
    assert all(key not in others for key, others in pairs.items())


@pytest.mark.parametrize(("address", "setting", "expected"), [
    ("localhost:1729", "", False),
    ("127.0.0.1:1729", "", False),
    ("brain.example.com:1729", "", True),
    ("https://brain.example.com:80", "", True),
    ("localhost.example.com:1729", "", True),
    ("typedb:1729", "false", False),
    ("localhost:1729", "true", True),
])
def test_password_is_only_sent_unencrypted_when_asked(monkeypatch, address, setting, expected):
    monkeypatch.setenv("TYPEDB_TLS", setting)
    assert graph._tls_enabled(address) is expected


def test_bad_tls_setting_is_refused(monkeypatch):
    monkeypatch.setenv("TYPEDB_TLS", "flase")
    with pytest.raises(graph.BrainConfigError):
        graph._tls_enabled("localhost:1729")


def test_remote_server_needs_a_password(monkeypatch):
    driver = types.ModuleType("typedb.driver")
    for name in ("Credentials", "DriverOptions", "DriverTlsConfig", "TypeDB"):
        setattr(driver, name, None)
    monkeypatch.setitem(sys.modules, "typedb", types.ModuleType("typedb"))
    monkeypatch.setitem(sys.modules, "typedb.driver", driver)
    monkeypatch.setenv("TYPEDB_PASSWORD", "")
    with pytest.raises(graph.BrainConfigError, match="TYPEDB_PASSWORD is not set"):
        graph.open_driver("brain.example.com:1729")


def test_text_cannot_escape_a_query_string():
    assert graph.tql('a"; delete $b; \\') == '"a\\"; delete $b; \\\\"'
