## Project: Mapster Shop

### Tech Stack
- **Backend:** ASP.NET Core on .NET 10 (C#) — source at `src/MapsterShop.Api`, one folder per feature under `Features/`
- **ORM:** Entity Framework Core 10.0.15, PostgreSQL — entities beside their feature, EF configurations at `src/MapsterShop.Api/Data/Configurations`, generated migrations at `src/MapsterShop.Api/Data/Migrations` (never hand-edited)
- **Auth:** JWT bearer tokens — stateless, sent in the `Authorization` header
- **Mapping:** Mapster — one `IRegister` per feature, reads projected with `ProjectToType`

### Key Rules
- Backend and frontend are **separate concerns** — never mix them in a single agent
- No business logic in controllers — controllers delegate to a scoped service
- Request models are validated before the service is reached; services assume valid input
- A listing endpoint's query surface is exactly what the service's `Filterable`/`Sortable` allowlists declare — never widen one without meaning to
- Soft delete is enforced by a global query filter on the DbContext — never call `Remove(entity)`, set `IsDeleted` instead
- CRUD lives in `CrudService<TEntity, TId, TCreate, TUpdate, TListRequest, TListItem>` — derive from it rather than re-writing paging, filtering or sorting per feature
- Never hand-edit files under `Data/Migrations/` — change the entity and run `dotnet ef migrations add`
- Endpoints are authenticated by JWT bearer token; the fallback policy denies anonymous access unless an endpoint opts out with `[AllowAnonymous]`

### Agents
- `backend-developer` — C# backend only — ASP.NET Core controllers, scoped services, EF Core entities and migrations, DTOs. Never touches frontend code.
- `backend-tester` — C# backend tests only — xUnit test projects under tests/. Writes tests for code it did not write, and never edits production code to make one pass.
- `pr-reviewer` — Reviews one shard of a change — a PR or a working-tree diff, prepared by review-plan.sh — with the shared review pipeline, in a clean context, and writes the raw finding list to the review dir. Never edits code, never posts to GitHub.

### Skills

**Backend**
- `backend-code-quality`
- `backend-controller`
- `backend-entities`
- `backend-migrations`
- `backend-models`
- `backend-service`
- `backend-tests`

**Workflow**
- `deliver`
- `implement-plan`
- `list-skills`
- `plan-task`
- `pr`
- `pr-self-check`
- `pr-watch`
- `regenerate-migration`
- `retro`
- `review-pr`
- `self-check`
- `trace-ticket`
- `verify-change`

### Branching

`<github-user>/<branch-slug>`, off `main`.
Created by `.claude/scripts/pr.sh`, which is the only thing permitted to push a
new branch or open a PR — and every PR it opens is a draft.

### The loop

```
/loop /deliver "a one-line description of the work"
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


<!--
  This file is generated by claude-kit. The Agents and Skills lists above are
  derived from the resolved fragment set, so they cannot drift from what is
  actually in .claude/agents/ and .claude/skills/. Re-run the generator rather
  than editing those lists by hand.
-->
