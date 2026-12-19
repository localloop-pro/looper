# TypeDB in Coolify (Looper brain)

Host check 2026-12-20 (Coolify host 167.86.79.151): 43 GB RAM free of 62, 16 cores,
disk 89 % used with 23 GB free. TypeDB fits beside the Looper API; the disk is the
thing to watch, so clean unused images in Coolify → Server → Cleanup first.

## Add the service

1. Coolify → project **LocalLoop Live** → production environment → New resource →
   **Docker Compose** → paste `docker-compose.yml` from this folder.
2. Leave it without a domain and without a published port: only containers on the
   Coolify network reach it, as `typedb:1729`.
3. Deploy. First boot takes up to a minute (the health check allows 60 s).

## Change the default password (once)

Community Edition starts with user `admin`, password `password`. In the Coolify
terminal of the TypeDB container:

```bash
typedb console --address=127.0.0.1:1729 --username=admin --password=password --tls-disabled
```

then inside the console:

```
user password-update admin
```

Type the new password twice. Keep it in the password manager only.

## Point Looper at it

In the Looper API's Coolify environment:

```
TYPEDB_ENABLED=true
TYPEDB_ADDRESS=typedb:1729
TYPEDB_USERNAME=admin
TYPEDB_PASSWORD=<the new password>
TYPEDB_TLS=
TYPEDB_VERSION=3.12.1
```

Redeploy the API, then run the schema migration from the API container:

```bash
python -m brain.migrate && python -m brain.seed_geo
```

`TYPEDB_ENABLED=false` keeps the API serving from SQLite exactly as today, so this
can be switched on and off without a code change.

## Version note

`requirements-brain.txt` on `main` still pins `typedb-driver==2.28.4` (TypeDB 2 line,
TypeQL 2 schema files). The TypeDB 3 move is PR #287. Deploy this 3.12.1 service only
with the PR #287 code line; for the `main` code line use `typedb/typedb:2.29.1` and the
2.x data path `/opt/typedb-server-linux-x86_64/server/data` instead.

## Capacity

| Resource | Limit here | Why |
|---|---|---|
| Memory | 4 GB cap | TypeDB idles near 1–2 GB; the cap protects the other 60 containers |
| Disk | one named volume | Bondi-scale graph is well under 1 GB; back it up with the Coolify volume backup |
| Port | internal 1729 only | nothing outside the host should reach the brain |
