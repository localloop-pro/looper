# looper#263 — lock GET /api/ingest/status with bridge HMAC

**Decision:** `GET /api/ingest/status` verifies the same `X-HC-*` HMAC as POST ingest,
over an **empty raw body** (`b""`). Unsigned callers get 401; no new env var.

**Why not origin key alone:** the Cloudflare Worker adds `x-looper-origin-key` on
every proxied request, so origin lock does not hide the cockpit from anonymous
traffic through `api.localloop.ai`.

**Callers updated:** pytest `signed_get`, `tools/e6_nonprod_check.py`, looper-bot
`bridgeStatus` (reads `HYBRIDCARD_INGEST_SECRET` from env when set).