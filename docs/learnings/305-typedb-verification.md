# [#305](https://github.com/localloop-pro/looper/issues/305) · TypeDB 3 verification

[PR #287](https://github.com/localloop-pro/looper/pull/287) owns the migration.
At [ec6a4d5](https://github.com/localloop-pro/looper/tree/ec6a4d520c8214e5e3926ec0dc3f167df3b166a7),
the driver pin changes alongside session removal, direct transactions in
`brain/client.py` and `brain/migrate.py`, and revised TypeQL in `brain/schema/`.
Keep these together. A driver-only bump would leave the 2.x calls behind.

| Server / Python driver | Evidence |
| --- | --- |
| Core 2.29.1 / 2.28.4 | Historical local baseline on the 2.x line. See [the pin](https://github.com/localloop-pro/looper/blob/8e3415ff777d985157e264565ec020393203942f/requirements-brain.txt). |
| 3.11.5 / 3.11.5 | Earlier local pass reported by #287. |
| 3.12.1 / 3.12.1 | **Pending** on the candidate. Ordinary CI skips the real graph suite. |

## Verify the candidate locally

Use a fresh checkout of #287 with Python 3.12, Docker running, no service
credentials and port 1729 free. From its root, check the commit and pin first.
The same test path on the 2.x baseline runs only one test against Core 2.29.1.

```bash
git rev-parse HEAD
cat requirements-brain.txt
cd backend && python3 -m venv .venv &&
  .venv/bin/pip install -r requirements.txt -r requirements-dev.txt -r ../requirements-brain.txt &&
  docker run -d --rm --name looper-305 -p 127.0.0.1:1729:1729 typedb/typedb:3.12.1
```

Only after this container starts successfully and the server is ready, run
from the same backend directory. Stop the disposable container even on failure.

```bash
RUN_TYPEDB_INTEGRATION=1 TYPEDB_ADDRESS=localhost:1729 \
  .venv/bin/python -m pytest -v tests/test_typedb_integration.py
docker stop looper-305
```

Record the SHA, both versions and pass/fail/skip counts on #287. Require
all collected cases to pass with zero skips before marking parity verified.

- **Import** — apply schemas to fresh test databases, run both seeders twice
  and ingest synthetic signed data.
- **Reads** — confirm the graph engine actually ran and compare discover,
  related and within results against SQLite fallback.
- **Sync** — verify updates and moves without duplicates, stale update
  rejection and full sync recovery of a missed post.

Keep `TYPEDB_ENABLED=false` outside the fixture. Server and data cutover
each need separate owner approval. For rollback, retain the unchanged
[2.x checkout](https://github.com/localloop-pro/looper/tree/8e3415ff777d985157e264565ec020393203942f),
its environment and Core 2.29.1 data together. Discard the test instance
and return to that pair without opening 3.x data with 2.x.
