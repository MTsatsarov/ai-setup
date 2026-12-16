---
name: manual-qa
description: QA a change in the running app like a human tester — drives a real browser, covers happy and unhappy paths, and reports findings without fixing them. Human-triggered; the loop suggests it and never runs it.
argument-hint: "[<task id> | \"free-text: what to test\"] — optional; defaults to auto-detect from the change"
---

# /manual-qa — Drive the App Like a Person

**Not in the loop.** `/deliver` prints `/manual-qa <ID>` as a next command and
stops. QA drives a real browser against a real running stack; it stays
human-triggered, because it has no gate behind it and no bounded fix loop.

Read `.claude/skills/shared/qa-test-plan.md` in full first — it is the
discipline this skill executes.

## Step 1 — Resolve what to test

Three modes:

- **task-driven** — a task id: read `docs/plans/<ID>.md` and its
  `qa.what`, and report to `docs/qa/<ID>.md`
- **free-text** — test exactly what was asked, report to
  `docs/qa/<kebab-slug>.md`
- **change-driven** — no argument: derive the scope from the change set, the
  same way `.claude/skills/shared/review-pipeline.md` §1 does, `-uall` included

## Step 2 — Gate on the environment

```bash
.claude/scripts/qa-env.sh --start
```

`VERDICT: BLOCKED` → stop, and print its `CAUSE:` and `HINT:` lines verbatim.
Do not improvise around a blocked environment; a QA pass against a half-started
stack produces findings that are all about the stack.

`VERDICT: READY` → carry any `WARN:` lines into the agent prompt, so a known
quirk is not reported as a discovery, and keep the `ORIGIN:` line — it is the
only URL the agent may drive.

**Establish the auth context.** Ask the user who the browser is signed in as
(and which tenant/account, if the app has them), and whether that identity can
run every case. The agent never logs in or switches identity; if a case needs a
different identity, plan it as a separate dispatch and ask the user to switch
between dispatches.

## Step 3 — Build the test plan

Write the numbered cases **before driving anything**, per `qa-test-plan.md` §1.
Ask any batched expectation questions now.

**Read the task journal** when there is a task id: `$MAIN/docs/plans/<ID>.journal.md`
(format: `.claude/skills/shared/task-journal.md`; `$MAIN` is the main checkout). It
holds the backend's Contract and Decisions, what the tester covered and left
uncovered, and what `/pr-self-check` fixed or left open. Every Decision the UI can
reach becomes a case proving it; every **Not covered** row and every open or
deliberate review finding gets a case — those are the paths no automated check
has looked at. **The task still wins:** a Decision that contradicts an acceptance
criterion is a case expecting what the *criterion* says, reported as an issue.
After the report, append a `## manual-qa` section: the counts, the report path,
and one line per FAIL.

## Step 4 — Dispatch

Hand the `qa-web` agent the plan, the `ORIGIN:`, and the auth context. It is a
subagent for context cost: a single accessibility-tree read can return tens of
thousands of characters, and that belongs in its context, not this one.

Number cases globally (`Case 3/7` means the same thing in every dispatch). One
dispatch per auth context; never ask the agent to switch identity mid-run.

## Step 5 — Report

Write `docs/qa/<ID>.md`, evidence under
`docs/qa/evidence/<ID>/`:

```markdown
# QA: <ID>

**Recorded:** <ISO timestamp>
**Build verified:** <the artifact from the diff you confirmed was live>
**Cases:** <n executed> / <n planned>

## Summary
| # | Case | H/U | Result |

## Findings
## Not tested
## Left behind
```

Run the consistency check in `qa-test-plan.md` before writing. Then stop — this
skill reports; it does not fix.
