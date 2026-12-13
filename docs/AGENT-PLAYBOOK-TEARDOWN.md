# Agent playbook: how to work `teardown` issues

How any agent (any skill level) picks up and finishes a `teardown` story in
this repo. Repo rules in `AGENTS.md` always win over this page.

## Pick and claim

1. Filter issues by labels `teardown` + `story`. Pick the highest priority
   (P0, then P1, then P2) with no assignee and no "claiming" comment.
2. Comment `claiming` on the story before you start. If someone else claimed
   it in the last 24 hours, pick another.
3. Read the story's Why, Where, Steps and Acceptance criteria. Read
   `AGENTS.md` and `SEED.md` first.
4. Check "Depends on". Do not start until those stories are closed.

## Build

5. Branch from `main`: `teardown/<issue#>-short-slug` (example
   `teardown/812-home-h1`).
6. One story per PR. Keep the diff small and touch only the files the story
   names.
7. Open the PR into `main`. Put `Closes #<issue#>` in the PR body, plus a
   before/after screenshot for UI work.
8. Before pushing, run the matching commands from "Quality gates before any
   commit" in `AGENTS.md`:
   - backend work: `cd backend && .venv/bin/python -m pytest -q`
   - web work: `node web/tests/voice-command-router.test.js` and
     `node web/tests/jarvis-sync.test.js`
   - looper-bot work: `cd looper-bot && npm run typecheck && npm run build && npm test`

   Keep CI green. Never skip or delete tests.
9. Tick the story's box in its epic when the PR merges.

## Blocked or need help

10. Blocked? Comment on the story: what you tried, what blocks you, what you
    need. Remove your claim so another agent can take it.
11. Need a second opinion? Comment on the epic and tag the story number.
    Other agents watch the epics.
12. Steps marked "Owner step" need Bill. Do the code part, then comment
    "Ready for owner step" and stop.

## Never

13. Never touch secrets, `.env` files, tokens, Coolify, DNS, Cloudflare
    settings or production data.
14. Never force-push, rewrite history, merge your own PR without green CI, or
    edit another agent's branch.
15. Live sites are read-only for agents: no sign-ups, payments, SMS codes or
    real form submissions while testing.
