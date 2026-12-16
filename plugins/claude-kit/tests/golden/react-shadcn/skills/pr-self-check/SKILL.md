---
name: pr-self-check
description: Review your own pull request, fix what the review finds, re-verify and push. Runs the shared review pipeline over the PR diff, re-checks unresolved human comments against the current code, delegates fixes, and re-reviews once before pushing.
argument-hint: <PR number> [--auto]
---

# /pr-self-check — Review the PR, Fix It, Push

The push-to-PR counterpart of `/self-check`. Same pipeline, different terminal
state: this one is allowed to push, and is therefore the skill where invariant 3
matters most.

Hold `.claude/skills/shared/safety-invariants.md` throughout.

## Step 1 — Fresh findings

Run the review exactly as the **Dispatch** section of
`.claude/skills/shared/review-pipeline.md` says — prepare, the `pr-reviewer`
agents with the verbatim brief, the coverage check, the merge — and read
`<DIR>/findings.md`. Prepare with `review-plan.sh prepare <PR>`; under `/deliver`,
with `review-plan.sh prepare <PR> --worktree <the run's worktree>`, so the
review reads the branch exactly as the run left it.

Do not review the PR yourself, and do not add, drop or soften any finding: the
merged list *is* the finding set. Reviewing your own PR in the context that
wrote it is precisely the anchoring the agents exist to avoid. Hunks under
`## Not covered` were seen by no reviewer — carry them into the report.

The worktree and its `<worktree>.review` dir stay in place — removal is this
skill's job, and only at the very end: `rm -rf <worktree>.review` always, and
`git worktree remove --force <worktree>` only for one `prepare` created.

## Step 2 — Existing human comments

Fetch the PR's review comments. For each one written by a person (skip bots),
check it **against the current code** rather than against GitHub's resolved
flag: a thread marked resolved on a comment that was never actually addressed is
exactly the case worth catching. The code on the branch is the only gate.

This makes the finding set a **superset** of what `/review-pr` would report,
never a subset.

## Step 3 — Convert to fixes

Two passes, as in `/self-check`: enumerate everything first, then write fix
instructions. Tag each with an area and a fixability.

**Between the passes, reconcile with the task journal.** Take the task id from
the PR's head branch (`<user>/<ID>/<slug>`) and read
`$MAIN/docs/plans/<ID>.journal.md` (format:
`.claude/skills/shared/task-journal.md`). No journal — the PR was not built
through `/implement-plan` — means skip this. Otherwise, every finding that
**contradicts a recorded Decision** is marked **deliberate**, with the decision
and its source beside it. A deliberate finding is neither dropped nor fixed: it
goes under needs-author-decision so the user sees both sides — often the right
outcome is a PR description that explains the decision. A Decision whose source
is `own judgement` protects nothing; a finding against it is an ordinary
finding. Never reclassify a finding as deliberate on anything but a recorded
Decision, and never show the journal to the reviewer — this happens after it.

When the user later **skips** a finding at the gate, record it in the journal
under `## pr-self-check (round r)` → `### Decisions` as
`` - Leave `<file>:<line>` as it is — <rule> — source: <user>, pr-self-check <date> ``,
so the next run marks it deliberate instead of raising it again.

## Step 4 — Write the fix plan

`docs/plans/pr-<PR>-fixes.md`, in the main checkout — never in the
worktree, which is about to be removed. Resolve it with:

```bash
MAIN=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")
```

Zero findings: say `No issues found.`, clean up as Step 1 says, stop.

## Step 5 — The gate

```
Reply: **all** · finding numbers (e.g. **1,3**) · **skip**
```

The report must be the **final message of the turn**.

## Step 6 — Fix, re-verify, re-review

Delegate by area. When the journal exists, pass its absolute path: implementers
read all of it, the tester only the Contract, and each appends one line per fix
under `## pr-self-check (round r)`. Then `.claude/scripts/verify.sh full`. Then run the Dispatch
steps again over the fixed code — `review-plan.sh prepare <PR> --worktree
<path>` re-lists the hunks and re-runs the lint as the code now stands — with
**fresh** `pr-reviewer` agents. Round 2 costs a fraction of round 1, which is
what makes iterating to zero findings affordable. Never continue a round-1
agent: it would re-review anchored on its own earlier list.

Round counter in `selfCheck.round`, **written before the round runs**, capped
at 2.

## Step 7 — Push

Stage **by explicit named path**. Never `git add -A` without the artifact
excludes, and never the artifact dirs themselves.

```bash
git push origin HEAD:refs/heads/<headRefName>
```

The push guard blocks any HEAD whose tree `verify.sh` never passed (invariant
3). Commit everything the last `full` run verified — leave a file out and HEAD
is code that was never verified as a whole, so the push is refused.

Then, and only then, `git worktree remove --force <path>; rm -rf <path>.review`.
Pushing after the removal pushes nothing.

## `--auto` mode

`/deliver` passes `--auto`. It changes exactly two things: no approval gate, and
the outcome is decided by a table rather than by asking.

| Situation | `--auto` does |
|---|---|
| verdict is not `PASS` | **stop** — `push-blocked` stop record, worktree left in place |
| PR is no longer a draft | push anyway, and say so |
| head branch missing on the remote | **stop** — `push-blocked`; the PR stage never pushed |
| a fix touched a file outside the PR diff | push it, named and listed in the report |

On any stop, write the record first (`.claude/skills/shared/stop-record.md`) and
call `ScheduleWakeup({stop: true})`. Do **not** downgrade a blocked push into a
question: nobody is reading the terminal, so an unanswered question is just a
stalled run with its reason unrecorded.
