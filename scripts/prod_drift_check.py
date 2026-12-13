#!/usr/bin/env python3
"""Read-only production drift check (looper#248).

GETs /openapi.json and /health from the live API and compares its method+path
pairs with the local app. Sends only GET; no credentials, cookies, redirects
or retries. Exit 0 = match, 1 = drift, 2 = could not fetch/parse.
"""

import argparse
import json
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
MAX_BYTES = 2_000_000


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(url, method="GET", timeout=10):
    """Return (status, body). Only GET is permitted."""
    if method != "GET":
        raise ValueError("Only GET is permitted")
    req = Request(url, method=method, headers={"User-Agent": "Looper-prod-drift/1"})
    try:
        with build_opener(NoRedirects()).open(req, timeout=timeout) as response:
            body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise ValueError("response exceeds 2 MB")
            return response.status, body
    except HTTPError as error:
        with error:
            return error.code, b""


def operations(spec):
    """Set of 'METHOD /path' strings from an OpenAPI document."""
    return {
        f"{method.upper()} {path}"
        for path, item in spec["paths"].items()
        for method in item
        if method in METHODS
    }


def compare(local, live):
    """Return (missing_on_live, extra_on_live), both sorted."""
    return sorted(local - live), sorted(live - local)


def local_spec(path):
    if path:
        return json.loads(Path(path).read_text())
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    from main import app  # noqa: E402

    return app.openapi()


def live_commit(body):
    try:
        commit = json.loads(body).get("commit")
    except (ValueError, AttributeError):
        return "unknown"
    return commit if isinstance(commit, str) and commit else "unknown"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="https://api.localloop.ai")
    parser.add_argument("--timeout", type=float, default=10)
    parser.add_argument("--local-openapi", help="JSON file instead of importing the app")
    args = parser.parse_args(argv)
    base = args.base_url.rstrip("/")

    try:
        status, body = request(base + "/openapi.json", timeout=args.timeout)
        if status != 200:
            print(f"ERROR /openapi.json returned HTTP {status}")
            return 2
        live = operations(json.loads(body))
        local = operations(local_spec(args.local_openapi))
        h_status, h_body = request(base + "/health", timeout=args.timeout)
    except (OSError, URLError, ValueError, KeyError, AttributeError, TypeError) as error:
        print(f"ERROR could not complete the check: {type(error).__name__}")
        return 2

    commit = live_commit(h_body) if h_status == 200 else "unknown"
    print(f"live /health commit: {commit} (HTTP {h_status})")
    missing, extra = compare(local, live)
    for item in missing:
        print(f"MISSING on live: {item}")
    for item in extra:
        print(f"EXTRA on live:   {item}")
    if missing or extra:
        print(f"DRIFT: {len(missing)} missing, {len(extra)} extra")
        return 1
    print(f"OK: {len(local)} operations match")
    return 0


if __name__ == "__main__":
    sys.exit(main())
