# 248 — Read-only production drift check

`scripts/prod_drift_check.py` GETs `/openapi.json` and `/health` from the live
API and compares its method+path pairs with the app in this checkout. Only GET
is ever sent (`request()` raises on anything else); no secrets or cookies.
`.github/workflows/prod-drift.yml` runs it daily and fails on drift.

Exit codes: 0 match, 1 drift (missing/extra paths are listed), 2 could not fetch.

Run it yourself (copy-paste, from the repo root):

```bash
python3 -m venv backend/.venv && backend/.venv/bin/pip install -r backend/requirements.txt
backend/.venv/bin/python scripts/prod_drift_check.py --base-url https://api.localloop.ai
```

Verify the tests: `cd backend && .venv/bin/python -m pytest -q tests/test_prod_drift_check.py`

Expect it to fail until production is redeployed to match `main`; that is the
point. The `/health` commit is printed for information only.

Rollback: delete `.github/workflows/prod-drift.yml`.
