# LOOPER Brain — TypeDB Knowledge Graph (F2.1 / F2.2)

The brain is an **additive** layer over the transactional sources of truth
(SQLite for LOOPER, Supabase for the map, MongoDB for HybridCard).  TypeDB
stores *relationships* — geo hierarchy, business-to-suburb proximity,
archetype/skill graphs — that relational DBs model awkwardly.

TypeDB being down **never** blocks any API endpoint.  Set `TYPEDB_ENABLED=false`
(the default) to skip all brain calls transparently.

## Quick-start

### 1. Install TypeDB

```bash
# Docker (recommended for Coolify)
docker run -d --name typedb -p 127.0.0.1:1729:1729 typedb/typedb:3.12.1

# Or: https://typedb.com/docs/home/install
```

> **Note (gotcha):** on Bill's local machine, port 8000 is already taken by a
> local TypeDB server.  The backend runs with `LOOPER_PORT=8010` locally.

### 2. Install the Python driver

```bash
pip install -r requirements-brain.txt
```

The driver must match the server's minor version (a 3.12 driver cannot talk to a
3.11 server). Check yours with `typedb server --version`; for a 3.11.5 server use
`pip install typedb-driver==3.11.5`.

### 3. Run migrations

```bash
python brain/migrate.py
# → applies 001_geo.tql, 002_business.tql, 003_goes_with.tql, 004_community_pin.tql and later files (idempotent)
```

To see what would be applied without touching TypeDB:

```bash
python brain/migrate.py --dry-run
```

### 4. Seed geo data

```bash
python brain/seed_geo.py
# → inserts World → AU → NSW → Sydney → 21 eastern-suburbs suburbs
# → computes nearby relations (≤ 10 km pairs)
# Idempotent: safe to re-run.

python brain/seed_goes_with.py
# → loads which kinds of place go together, from data/goes_with.csv
# Edit that file and re-run to change the pairs.
```

### 5. Enable the brain in the backend

**In Coolify:** add these to the service env vars.

**Locally (brain scripts + backend):** export before running — brain scripts
read `os.getenv()` at import time, so a `.env` file is not enough unless
the backend loads it via `python-dotenv`. Use shell exports instead:

```bash
export TYPEDB_ENABLED=true
export TYPEDB_ADDRESS=localhost:1729   # or typedb:1729 inside Docker
```

| Variable | Default | Notes |
|---|---|---|
| `TYPEDB_USERNAME` | `admin` | |
| `TYPEDB_PASSWORD` | none | Required unless TypeDB runs on this machine |
| `TYPEDB_TLS` | on, except on this machine | Keep on for the cloud. Set `false` only for a private Docker network |

The `GET /api/discover` endpoint will then route through the TypeDB graph
engine instead of the SQLite haversine fallback. It returns the same businesses
either way. `GET /api/related?business_id=1` ("what nearby goes with this?")
follows the category pairs in the graph, with SQLite as its fallback.

`GET /api/within?place=Waverley Council&category=café` answers from any block of
the map: suburb < council < city < state < country. Everything nested inside the
block counts. If it has no answer, the next block out is tried, and `found_in`
says where the answer came from. The graph does this with a recursive function
sent inside the query (`with fun`), so no "Bondi is in Australia" links are stored.

Ask Looper gets this through `GET /api/search?ask=any bakeries near Bondi?`.

To add a place, add a row to `data/suburbs.csv` (two councils: separate them with
`;`) and re-run `seed_geo.py`.

### 6. Nightly full sync (F2.2)

Run once after enabling to backfill existing SQLite businesses:

```bash
python brain/full_sync.py
```

Coolify Scheduled Task: `0 3 * * *` (3 AM UTC daily).  
Command (in Docker container): `python /app/looper/brain/full_sync.py`

## Files

| File | Purpose |
|------|---------|
| `schema/001_geo.tql` | Geo hierarchy: World → Country → State → City → Suburb |
| `schema/002_business.tql` | Business entity + serves_area / franchise / subsidiary |
| `schema/003_goes_with.tql` | Business categories and which ones go together |
| `places.py` | The blocks and what sits inside what |
| `data/goes_with.csv` | The category pairs |
| `schema/004_community_pin.tql` | LocalLoop map post (news, offer, sale ...) filed in its PO Box block or suburb, linked to the business that posted it |
| `data/suburbs.csv` | Seed data: 21 Eastern Suburbs + Byron Bay |
| `migrate.py` | Schema migration runner (tracks applied in `.applied_migrations`) |
| `seed_geo.py` | Seeds the geo hierarchy + nearby relations |
| `seed_goes_with.py` | Loads the category pairs |
| `client.py` | The one place that connects to TypeDB (login, encryption, timeouts) |
| `sync.py` | Per-event sync (called from ingest.py as BackgroundTask) |
| `schema/006_zone_marker.tql` | Local Loop zone marker (keyed by the map's `marker_id`) filed in its suburb, with its totals |
| `sync_zones.py` | Reads the public LocalLoop zone list and links each marker to its suburb. `--dry-run` shows it without writing |
| `full_sync.py` | Nightly full sync CLI |

## Acceptance (F2.1)

```bash
python brain/migrate.py && python brain/seed_geo.py
# Then in the TypeDB Studio or typedb-console:
# match $a isa suburb, has name "Bondi Beach";
#   nearby (region-a: $a, region-b: $b); $b has name $n;
# Expected: Tamarama, Bondi, North Bondi, Bronte, Clovelly, ...
```

## Acceptance (F2.2)

```bash
# Send a signed test deal (business lat/lng in Bondi area)
python backend/tests/send_signed_event.py
# Then verify in TypeDB Studio:
# match $b isa business_entity, has name "Test Café";
#   located_in (contained: $b, container: $s); $s has name $sn;
# Expected: a Bondi suburb
```

## TypeQL version note

Schemas and queries are TypeQL 3.x. They do not run on TypeDB 2. See
[the decision note](../.SEED/decisions/typedb3-goes-with.md).

## A self-hosted TypeDB is NOT exposed to the internet

Its port 1729 must remain internal-only (Coolify network policy, no public
route). TypeDB Cloud is reached over TLS with a login instead.
