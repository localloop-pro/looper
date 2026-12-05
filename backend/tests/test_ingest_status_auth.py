"""looper#263 — GET /api/ingest/status requires bridge HMAC (empty body)."""
from tests.conftest import signed_get


def test_ingest_status_unsigned_is_401(client):
    assert client.get("/api/ingest/status").status_code == 401


def test_ingest_status_signed_is_200(client, db):
    resp = signed_get(client, "/api/ingest/status")
    assert resp.status_code == 200
    body = resp.json()
    assert "counts" in body and "recent_events" in body
    assert body["counts"]["total_events"] == 0


def test_ingest_status_wrong_secret_is_401(client):
    assert signed_get(client, "/api/ingest/status", secret="wrong").status_code == 401