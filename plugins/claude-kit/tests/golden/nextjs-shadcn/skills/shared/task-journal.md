# Task journal — one shared page per task

*Not a skill. Read by `/implement-plan`, `/pr-self-check`, `/manual-qa` and the
agents they dispatch.*

## Why it exists

One task passes through a chain of agents — `backend-developer`, `backend-tester`, `frontend-developer`, the fix
agents, `qa-web` — and each starts with an empty context. Without a shared
record, the only thing passed between them is the orchestrator's summary, and
the details that matter fall out of it:

- the frontend agent re-derives endpoint, model and permission names from the
  backend's code, and sometimes guesses one
- a fix agent "fixes" a decision the backend made on purpose, because nothing
  said it was on purpose
- QA tests against the diff without knowing which defaults were intended

The journal is the record that travels instead: every agent reads it before it
starts and appends its own section before it ends.

## Where

```
$MAIN/docs/plans/<ID>.journal.md
```

Always in the **main checkout**, never in a worktree — resolve `$MAIN` with
`dirname "$(git rev-parse --path-format=absolute --git-common-dir)"`, exactly
as `plan-state.sh` does, so it survives worktree removal. Like everything under
`docs/plans/`, it is a working artifact: **never staged, never
committed** (`protect-plan-artifacts.sh` enforces it).

`/implement-plan` creates it. A skill that finds no journal for its task (a
change not built through `/implement-plan`) skips every journal step — it never
invents one from the diff.

## Who reads, who writes

| Who | Reads | Appends |
|---|---|---|
| `backend-developer` | everything | `## backend-developer` |
| `backend-tester` | **the Contract only** | `## backend-tester` |
| `frontend-developer` | everything | `## frontend-developer` |
| fix agents (`/pr-self-check` Step 6) | everything | one line per fix, under the round's section |
| `/pr-self-check` itself | everything, *after* the review | `## pr-self-check (round r)` |
| `/manual-qa` itself | everything, when it plans the cases | `## manual-qa`, after the report |
| **`pr-reviewer`** | **never** | **never** |

**The reviewer never reads it.** It reviews like a colleague handed the change
cold — the diff and the codebase, nothing else. A reviewer that knows the
developer's reasoning judges the code through the developer's eyes and stops
finding what a fresh reader would. The journal's Decisions are reconciled with
the findings *afterwards*, by `/pr-self-check`, never by giving the reviewer
more context.

**The tester reads the Contract only** — the names it needs to call the code,
not the reasons it was built that way. Same principle as the reviewer, and the
same reason `/implement-plan` never gives the implementer the Tests section: a
test written by someone who knows why the code is right agrees with it, and a
test that agrees with the code cannot catch it.

## Format

Append-only. Never edit or delete another agent's section; a correction is a
new line in your own. Keep each section short — names and facts, not prose.

```markdown
# <ID> — <task title>

## backend-developer
### Contract
- Endpoint: `GET /api/invoices/{id}/payer` → `PayerResponse { id, name, type }`
- Permission: `invoices.payments.view`
- Migration: `AddPayerToInvoicePayment` — `invoice_payments.payer_id` (nullable FK)
### Decisions
- Payer is optional and defaults to the buyer — source: ticket comment 3
- Kept the old `client_id` column; the importer still writes it — source: own judgement
### Open
- Not done: bulk edit of payer (not in the task)

## backend-tester
### Covered
- default-to-buyer, explicit payer, payer from another tenant → rejected
### Not covered
- concurrent edit — needs a seam on the payments repository (reported)

## frontend-developer
- Payer dropdown on the payment form, guarded by `invoices.payments.view`
- Deviation: none

## pr-self-check (round 1)
- 6 findings: 4 fixed, 1 needs author decision, 1 deliberate (see below)
- Deliberate: F3 "payer should be required" — conflicts with Decision "payer optional" (ticket comment 3); not fixed
- fix: F1 `payments.service.ts:42` — extracted the duplicate guard (backend-developer)

## manual-qa
- PASS 7 / FAIL 1 — report: docs/qa/<ID>.md
- FAIL: payer dropdown empty for a client without contacts
```

### What each section must contain

- **Contract** — every name another agent would otherwise have to dig out:
  endpoints (route or handler + verb), request and response shapes with their
  fields, permission names, user-facing string keys, migrations, settings,
  background jobs.
- **Decisions** — every choice the plan did not dictate, **with its source**:
  the task, a comment on it (who), the plan, or `own judgement`. A decision
  without a source cannot be told apart from a mistake.
- **Open** — what was left undone or out of scope, and why.

## What never comes out of it

**Never copy journal text into a commit message, a PR title or body, or a PR
comment.** Those are written fresh, for the people reading the repository: what
changed and why. The journal is the team's working note and names the setup,
the agents and the run; the repository's history should not.
