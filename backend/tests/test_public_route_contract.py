"""looper#249 — lock the public API route list.

The app's OpenAPI (method, path) pairs must equal APPROVED_ROUTES below, so a
route cannot be added, removed or re-exposed by mistake.

HOW TO UPDATE THE LIST (only when the change is intended and approved):
1. Run:  cd backend && python3 -m pytest tests/test_public_route_contract.py -q
2. The failure message names the routes "added" or "removed".
3. Edit APPROVED_ROUTES to match, keep it sorted, and say why in the PR.
New public writes stay locked (403) until a verified path exists.
"""
from main import app

APPROVED_ROUTES = [
    ("GET", "/"),
    ("GET", "/api/businesses"),
    ("GET", "/api/discover"),
    ("GET", "/api/identity/domains"),
    ("GET", "/api/identity/domains/{domain}"),
    ("GET", "/api/identity/health"),
    ("GET", "/api/ingest/status"),
    ("GET", "/api/pins"),
    ("GET", "/api/reviews/{business_id}"),
    ("GET", "/api/search"),
    ("GET", "/api/tourist-info"),
    ("GET", "/health"),
    ("POST", "/api/ingest/hybridcard-card"),
    ("POST", "/api/ingest/hybridcard-deal"),
    ("POST", "/api/onboard"),
    ("POST", "/api/pins"),
    ("POST", "/api/reviews"),
]


def _actual_routes():
    return sorted(
        (method.upper(), path)
        for path, ops in app.openapi()["paths"].items()
        for method in ops
    )


def test_openapi_routes_match_approved_list():
    actual = set(_actual_routes())
    approved = set(APPROVED_ROUTES)
    added = sorted(actual - approved)
    removed = sorted(approved - actual)
    assert not added and not removed, (
        f"Public routes changed. Added: {added}. Removed: {removed}. "
        "If intended, update APPROVED_ROUTES (see this file's docstring)."
    )


def test_approved_list_has_no_duplicates():
    assert len(APPROVED_ROUTES) == len(set(APPROVED_ROUTES))
