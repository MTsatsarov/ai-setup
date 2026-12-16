## Project: Nextjs shadcn

### Tech Stack
- **Backend:** NestJS 11 (TypeScript) — source at `apps/api/src`, one folder per feature
- **ORM:** Drizzle ORM 0.45.4, PostgreSQL — schema at `apps/api/src/db/schema`, generated migrations at `apps/api/drizzle` (never hand-edited)
- **Auth:** JWT bearer tokens — stateless, sent in the `Authorization` header
- **Authorization:** role-based (RBAC) — deny-by-default, roles checked declaratively at the endpoint
- **Mapping:** manual mapping — responses shaped by an explicit projection, computed fields via a pure mapper
- **Frontend:** Next.js 16 (App Router) — source at `apps/web/src`, styled with shadcn/ui + Tailwind

### Key Rules
- Backend and frontend are **separate concerns** — never mix them in a single agent
- No business logic in controllers — controllers delegate to injectable services
- Request DTOs carry class-validator decorators and pass through the global `ValidationPipe`
- Every read excludes soft-deleted rows — compose `eq(table.isDeleted, false)` into the `where`
- CRUD lives in `CrudService<TTable, TId, TCreate, TUpdate, TListRequest, TListItem>` — extend it rather than re-writing paging, filtering or sorting per feature
- Never hand-edit files under `apps/api/drizzle/` — change the schema and run `npx drizzle-kit generate`
- Endpoints are authenticated by JWT bearer token; the fallback policy denies anonymous access unless an endpoint opts out with `[AllowAnonymous]`
- Authorization is role-based and deny-by-default — a new endpoint is closed unless it explicitly opts out
- Frontend and backend are **separate concerns** — never mix them in a single agent
- Components are Server Components unless they need state, effects or browser APIs — add `"use client"` only then

### Agents
- `backend-developer` — TypeScript backend only — NestJS modules/controllers/services, DTOs, guards. Never touches frontend code.
- `frontend-developer` — Next.js App Router frontend only — pages, layouts, Server and Client Components, data fetching and forms. Never touches backend code.
- `backend-tester` — TypeScript backend tests only — Jest specs for the API. Writes tests for code it did not write, and never edits production code to make one pass.
- `qa-web` — Drives the running app in a real browser to execute a QA test plan. Reports findings with evidence; never edits code.
- `pr-reviewer` — Reviews one shard of a change — a PR or a working-tree diff, prepared by review-plan.sh — with the shared review pipeline, in a clean context, and writes the raw finding list to the review dir. Never edits code, never posts to GitHub.

### Skills

**Backend**
- `backend-code-quality`
- `backend-entities`
- `backend-migrations`
- `backend-models`
- `backend-module`
- `backend-permissions`
- `backend-tests`

**Workflow**
- `create-task`
- `deliver`
- `implement-plan`
- `list-skills`
- `manual-qa`
- `plan-task`
- `pr`
- `pr-self-check`
- `pr-watch`
- `regenerate-migration`
- `retro`
- `review-pr`
- `self-check`
- `task-question`
- `trace-ticket`
- `verify-change`

**Frontend**
- `frontend-api-client`
- `frontend-components`
- `frontend-forms`
- `frontend-pages`

### Branching

`<github-user>/<task-id>/<branch-slug>`, off `main`.
Created by `.claude/scripts/pr.sh`, which is the only thing permitted to push a
new branch or open a PR — and every PR it opens is a draft.

### The loop

```
/loop /deliver 86abc12
```

One stage per invocation, each in a fresh context, re-armed by `ScheduleWakeup`:

```
(no state) → planned → implementing → verified → pr-open → self-checked → ready
          ↘ (any boundary) ─────────────────────────────────────────────→ stopped
```

Every stage can also be run by hand: `/plan-task` → `/implement-plan` →
`/verify-change` → `/pr` → `/pr-self-check` → `/loop 15m /pr-watch`.

Two rules carry the whole design:

- **`.claude/scripts/verify.sh` is the only thing that decides whether a change
  works.** Never run the underlying build, lint or test commands by hand and
  judge the output yourself. Only its `VERDICT:` block counts.
- **Attempt counters live in `docs/plans/<ID>.state.json`, never in
  your head.** A compact resets what is only in context, which is exactly the
  runaway a bounded loop exists to prevent — read them back before continuing.

`docs/plans/**` and `docs/qa/**` are working artifacts.
They are deliberately **not** git-ignored, so they stay visible in `git status`
and keeping them out of the index stays an active decision.

### Loop Safety Invariants

The canonical list is `.claude/skills/shared/safety-invariants.md`. Everything
defers to it; this is a pointer, not a second copy. The four that matter most:

1. **Never run destructive git** — no `checkout`/`restore`/`stash`/`clean`/`reset --hard`.
2. **Never stage or commit `docs/plans/**` or `docs/qa/**`.**
3. **Never commit or push on a non-`PASS` verdict.**
4. **Never reach green by disabling a check.**

Invariants 1, 2 and 5 are enforced by `.claude/hooks/protect-plan-artifacts.sh`.
Invariant 3 is enforced by `.claude/scripts/verify-stamp.sh`: `pr.sh` and the
push guard refuse any tree `verify.sh` did not pass.
The mechanical code rules — skipped tests, suppressed warnings, `any` and
the rest listed in `.claude/hooks/code-rules.sh` — are blocked on Edit/Write,
and `verify.sh` fails on them over the branch. **A block is a rule break: fix
the code, never the rule.**
The rest are prose — which is exactly why they are written down once.
### Project knowledge and local rules

Two places in `.claude/` belong to this project, not to the generator, and a kit
update never touches them:

- **`.claude/knowledge/<topic>.md`** — facts that have no skill to live in: an
  integration's quirk, why a library was chosen, what a past investigation found.
  Each file opens with one line saying when to read it; `ls .claude/knowledge/`
  before working on an unfamiliar area. A rule or convention does not go here —
  it goes where the agent doing that work will read it.
- **`.claude/code-rules.local.tsv`** — code rules this team's reviews keep asking
  for, enforced by the same hook as the generated ones. `/retro` adds them.

### The setup is private

This repository is read by people the setup is not for. They may see that the
team uses AI — co-author lines are fine — but never the setup itself: no skill,
command, agent, script or hook name, no `.claude/` path, no
`docs/plans`/`docs/qa` path and no task-journal text in a commit
message, a PR title or body, or a review comment. Write those for the repository's
readers: what changed and why. `protect-plan-artifacts.sh` and `pr.sh` refuse text
that names the setup (the generated list: `.claude/scripts/setup-leak-check.sh`).
`.claude/` and `.claude-kit/` are excluded from git through
`$(git rev-parse --git-common-dir)/info/exclude`, never through a committed
`.gitignore` — that file would name the setup too.


<!--
  This file is generated by claude-kit. The Agents and Skills lists above are
  derived from the resolved fragment set, so they cannot drift from what is
  actually in .claude/agents/ and .claude/skills/. Re-run the generator rather
  than editing those lists by hand.
-->
