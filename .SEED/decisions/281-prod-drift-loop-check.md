# 281 - Run loop_check in the daily Production drift workflow

The route-only drift check passed even with an empty production database.
`scripts/loop_check.py` (GET/HEAD only, stdlib only) now runs as a second step
of the `drift` job; its non-zero exit on `NOT READY` fails the job and its log
shows the failing line, e.g. `FAIL search: 0 results (expected at least 2)`.

No secrets, permissions stay `contents: read`. Production behaviour is verified
by Bill via a manual `workflow_dispatch` run, not by this PR.

Rollback: delete the `loop_check.py` step from `.github/workflows/prod-drift.yml`.
