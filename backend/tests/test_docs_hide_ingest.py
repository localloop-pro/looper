"""looper#250 — internal ingest routes must not appear in the public API docs."""
from fastapi.testclient import TestClient

from main import app


def test_openapi_hides_ingest_routes():
    ingest = [p for p in app.openapi()["paths"] if p.startswith("/api/ingest")]
    assert not ingest, f"ingest routes listed in public docs: {ingest}"


def test_docs_page_does_not_list_ingest():
    body = TestClient(app).get("/openapi.json").text
    assert "/api/ingest" not in body
