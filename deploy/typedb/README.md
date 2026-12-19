# TypeDB in Coolify (Looper brain)

**Status: a plan on paper. Nothing here has been run.** Docker was not available
where this was written, so the compose file has never started a container, and the
commands below have not been executed against a TypeDB 3.12.1 server.

## What is verified, and how

| Claim | Checked against |
|---|---|
| Image `typedb/typedb:3.12.1` exists for amd64 and arm64 | Docker Hub tag API |
| Data directory is `/var/lib/typedb/data`; ports 1729 and 8000 | the image's own config |
| Default login is `admin` / `password` | TypeDB docs |
| A separate Coolify resource cannot reach a Service unless **Connect To Predefined Network** is on | Coolify docs, Services → Networking |
| The Looper API needs `TYPEDB_TLS=false` for a plain server that is not on its own machine | `brain/client.py` on PR #287 (TLS defaults to on otherwise) |
| The API image installs `requirements-brain.txt` and copies `brain/` to `/app/looper` | `backend/Dockerfile` on PR #287 |
| Host on 2026-12-20: 43 GB RAM available of 62, 16 cores, disk 89 % used, 23 GB free | `free`, `df`, `nproc` run by the owner |

## What is NOT verified

- That the Looper API runs on the host that was measured. `api.localloop.ai` sits
  behind Cloudflare, so DNS does not show its server. The `coolify` network does
  not reach across servers; if the API is elsewhere, this plan changes.
- How much memory and disk TypeDB uses for this graph. The 4 GB cap is a guess to
  protect the other containers, not a measured need.
- The health check, and whether Coolify applies the memory limit.
- Every command in "Steps" below.
- PR #287 (the TypeDB 3 code) has never run against a 3.12.1 server; it was tested
  against 3.11.5 with a 3.11.5 driver.
- Backups. No backup method is chosen yet.

## Which Looper code this goes with

Only PR #287 (driver `3.12.1`). `main` pins `typedb-driver==2.28.4` and cannot talk
to this server. No self-host image for the 2.x line was found (`typedb/typedb:2.29.1`
is not on Docker Hub), so there is no checked route for `main` as it stands.

**Map posts are not covered yet.** PR #288 (LocalLoop map posts and the PO Box
block) writes to TypeDB with the version 2 driver and TypeQL 2 schema. It will not
work against this server until it is ported onto PR #287. Six files overlap between
the two PRs, and both add a schema file numbered `003`. Until that port is done,
map posts still reach Looper's own table and `/api/search`, but not the graph.

## Steps

1. In Coolify, on the **same server** as the Looper API: New resource → Docker
   Compose → paste `docker-compose.yml`. No domain.
2. Turn on **Connect To Predefined Network** for it, then deploy.
3. Find its container name on the server (`docker ps --format '{{.Names}}' | grep typedb`).
   Compose services on this host are named `<service>-<resource id>`, so expect
   `typedb-<id>`. The address for Looper is that name plus `:1729`.
4. Change the default password from the Looper API container's terminal (it has the
   driver; the console is not confirmed to be inside the server image):

   ```bash
   cd /app/looper && python - <<'PY'
   import getpass
   from typedb.driver import TypeDB, Credentials, DriverOptions, DriverTlsConfig
   new = getpass.getpass("New admin password: ")
   with TypeDB.driver("typedb-<id>:1729", Credentials("admin", "password"),
                      DriverOptions(DriverTlsConfig.disabled())) as driver:
       driver.users.get_current().update_password(new)
   print("changed")
   PY
   ```

5. Looper API environment:

   ```
   TYPEDB_ENABLED=true
   TYPEDB_ADDRESS=typedb-<id>:1729
   TYPEDB_USERNAME=admin
   TYPEDB_PASSWORD=<the new password>
   TYPEDB_TLS=false
   ```

6. Redeploy the API, then in its terminal:

   ```bash
   cd /app/looper && python brain/migrate.py --dry-run
   ```

   ```bash
   cd /app/looper && python brain/migrate.py && python brain/seed_geo.py && python brain/seed_goes_with.py
   ```

`TYPEDB_ENABLED=false` returns the API to SQLite only, with no code change.
