# SEED.md — looper Knowledge Index

Current status: STATUS.md

Last updated: 2026-09-08

## What this project is

LOOPER — LocalLoop's community connection agent ("Looper" / Jarvis-like voice
bot + FastAPI search backend). Owner: Bill / QikFlo Pty Ltd. This repo is the
**bridge brain** between three systems:

- **LocalLoop Explore v11** (`llx11/localloop.pro-main`) — the live Mapbox map
  of local businesses (localloop.ai / localloop.pro).
- **HybridCard** (`hybridcard.ai/new-card`) — digital business cards with
  deals; SENDER of the HMAC bridge events.
- **Bondi Local Loop** — 156K-member Facebook group feeding members and news.

## Folder map

- `looper-bot/` — Electron voice companion (OpenAI Realtime over WebRTC,
  30 tools, artifact panel, animated face). The Jarvis UI.
- `backend/` — FastAPI + SQLite: search, onboarding, reviews, map pins,
  Facebook review-import pipeline (`services/facebook_pipeline.py`).
- `web/` — embeddable `looper-widget.js` chat widget (already wired into
  llx11 `index.html` `handleAIQuery`).
- `training/` — training-data export (HuggingFace JSONL).
- `plans/` — **`IMPLEMENTATION_PLAN.md` = master bridge plan. Start here.**
  Per-feature working files with checklists: `plans/features/01-…10-*.md`.

## Key documents

- `plans/BLIND-SPOTS-2026-09-08.md` — **read first:** outside audit of all three
  repos + live production probes, ranked blind spots, and the "one suburb, one
  loop" test plan with copy-paste checks.
- `plans/IMPLEMENTATION_PLAN.md` — the master plan: bridge looper ↔ llx11 map
  ↔ HybridCard, voice map control, TypeDB brain, multi-district onboarding
  bot, geo-locked news/podcast, Coolify deploy.
- `AGENTS.md` / `CLAUDE.md` — repo rules for coding agents.
- `.SEED/decisions.md` + `.SEED/decisions/` — decisions log (new entries:
  one file per PR in the folder). `.SEED/gotchas.md` — never repeat.
- `docs/LEARNINGS.md` + `docs/learnings/` — one lesson per merged PR (new
  entries: one file per PR in the folder, `<issue>-<short-slug>.md`).
- Frozen upstream contracts (canonical copies in HybridCard; index in this repo):
  `docs/CROSS-REPO-CONTRACTS.md` (BRIDGE-CONTRACT-v1, LOCALLOOP-BOT-GATEWAY-CONTRACT-v1,
  TYPEDB-GEO-HIERARCHY-SPEC — live paths in the sender repo).

## Sites

- localloop.ai — live LocalLoop Explore map (Site A, static JS + Supabase).
- hybridcard.ai — live HybridCard product (Next.js 16 + Mongo, Coolify).
- Facebook: facebook.com/groups/BondiLocalLoop (156K) + Byron Bay (6K).

## Next steps

- Step 1 of `plans/BLIND-SPOTS-2026-09-08.md` §5 is DONE (2026-09-08: the live
  map's `LOOPER_API_URL` is set and production answers). Run §5 steps 2–9 next
  (localloop.pro redirect, never seed fake data, repair localhost card links,
  turn on analytics, remove the fake rating, close the open review endpoint,
  two real options, then the Facebook post).
  Freeze new feature work until 10 strangers complete the loop (§5 success rule).
- Then implement `plans/features/` in order (01-foundation → …); tick each
  feature's checklist box when its Acceptance passes. Split done 2026-07-11.
