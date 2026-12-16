# Skill evals — compare two versions of a skill

Runs one skill under two versions of the `.claude/` setup (**A** = baseline, **B** = candidate) on the same frozen cases, several times each, has a judge model grade every output blind, and writes a side-by-side report. Use it before merging a change to a skill, an agent or the kit, to show the change helps rather than assume it.

Two suites exist: `review-pr`, and `ship` (**Ship replay** below), which re-implements a past task and compares it with what the original `/deliver` run produced. For a free, look-back measure of `/deliver` itself, see **Scorecard** below. The runner, safety layer and report are suite-agnostic; a new suite is a folder under `suites/`.

```bash
.claude/evals/eval.sh run --a ref:main --b local --cases 42,57,61 --runs 3
```

| `--a` / `--b` | Setup used |
|---|---|
| `local` | this checkout's `.claude/` as it is now, uncommitted edits included |
| `ref:<ref>` | this repo's `.claude/` at a branch, tag or commit — `ref:main`, `ref:v1.2`, `ref:3f9c2ab` (a bare ref works too) |
| `pr:<N>` | this repo's PR #N merged into its base (GitHub's merge ref) — what the setup will be once it merges. Its bare head would lack every setup change merged since it branched |
| `kit:<path>` | `.claude/` re-rendered from `.claude-kit/answers.json` with the claude-kit checkout at `<path>` (its `plugins/claude-kit` folder) — measures a **kit** change on this project before you upgrade |
| `dir:<path>` | any folder holding a `.claude` setup |

`kit:` is the one that only a generated setup has: point A at the kit you installed from and B at a kit branch, and the eval answers "does the new kit make this project's agents better?". Setup-only differences — the files you edited by hand after generating — are in `local` and `ref:` but not in `kit:`.

Other commands: `snapshot <PRs>` (freeze without running; `--suite ship` for task ids), `resume <run-dir>` (continue after an interruption, a budget stop or a fix — finished runs are kept), `judge <run-dir> [--force]`, `report <run-dir>`, `list`, `clean` (delete the arm clones).

Useful flags: `--runs 3` (per arm per PR), `-j 2` (PRs in parallel), `--model`, `--judge-model sonnet`, `--max-cost-usd 40`, `--gt-exclude login1,login2`.

Every project fact the harness uses — repo, base branch, plans directory, which paths are tests, which paths are generated — comes from `project.json`, which claude-kit writes. Regenerate rather than edit it.

## Scorecard — how much human work each /deliver run still needed

```bash
.claude/evals/scorecard.sh                     # every /deliver run in docs/plans
.claude/evals/scorecard.sh --since 2026-11-01
.claude/evals/scorecard.sh --no-classify       # free: no model call at all
```

Runs nothing. It reads the `/deliver` state files and run reports in `docs/plans/`, the PRs they opened and the human review on them, and writes `~/.demo-crm-skill-evals/scorecard/<stamp>/report.html` (+ `summary.md`, `data.json`; `latest` points at the newest).

| Metric | Meaning |
|---|---|
| Rework lines | lines changed in the PR's files by non-merge commits pushed after `/deliver` reported ready (the report's `Recorded` time + 10 min). Churn, so it can exceed what `/deliver` wrote. Generated files (the paths the setup's hooks guard) and lockfiles are left out |
| Rework % | rework ÷ the lines `/deliver` itself shipped |
| Human comments | inline, review and conversation comments by anyone but the PR author and bots |
| rule-broken / missing-rule / bug / business / discussion | each comment graded by a model (`--model`, default sonnet) against the setup **as it was when the PR was built** (this repo's `.claude/` on `origin/main` at that time) and against your setup today |

`rule-broken` is the number to drive down: the agents had the rule and did not follow it. `missing-rule` with no rule today is the backlog of rules to write. `business` is not the agents' fault.

Everything is cached under `scorecard/cache/` — merged PRs are fetched once and a comment set is graded once, so a rerun costs only what is new. `--refresh` refetches, `--reclassify` regrades, `--max-cost-usd` caps the grading (default 15).

Caveat: a reviewer who posts with `/review-pr` makes their comments AI-written; the scorecard cannot tell.

## Ship replay — would today's setup implement a past task better?

```bash
.claude/evals/eval.sh run --suite ship --cases PROJ-123 --dry-run   # free: freezes the task, prints every step
.claude/evals/eval.sh run --suite ship --cases PROJ-123             # one run of B=local against the original /deliver output
.claude/evals/eval.sh run --suite ship --cases PROJ-123 --a historical:stage2 --runs 2
```

It answers one question: *with my changed agents and skills, does the implementation of a task `/deliver` already did come out better than the original run's?* It replays **Stage 2 only** — `/implement-plan` on the frozen plan — from the exact commit the original run started at, then scores the result three ways and puts it next to what the original run produced.

**Manual only.** Nothing schedules it, and it is not part of `/deliver` or the scorecard. A human types the command, rarely: it costs real money and ties up the machine for the length of the run.

**When to use it** — after a change to an implementing agent (`backend-developer`, `backend-tester`, `frontend-developer`) or to a skill they load, when you want evidence the change helps before it merges. Also when the scorecard does not improve after a fix: replay a task whose review comments the fix was meant to prevent. **When not to** — changes to planning, `/pr-self-check`, `/review-pr` or `/manual-qa` (the replay does not run them; use `review-pr` or the scorecard), wording-only edits, and any task you would not trust the plan of.

| Case | a task id (`PROJ-123`) with `docs/plans/<ID>.{md,state.json}` in your checkout and a **merged** PR |
|---|---|
| `--a` | `historical` (default): the original run's output, the commit `/deliver` reported ready (report's `Recorded` + 10 min, as in the scorecard). `historical:stage2`: its first PR commit, the Stage 2 output before any self-check. Any normal spec runs a real arm A instead |
| `--b` | default `local`; any normal spec |
| `--runs` | default 1 |
| `--max-cost-usd` | default 30 |

**Frozen task.** `snapshot --suite ship <ID>` (or the first `run`) freezes into `~/.demo-crm-skill-evals/snapshots/<ID>/`: the plan and task text from `docs/plans/`, the PR number from the state file, the **base commit** (merge base of the PR's first commit with its base branch — where the original worktree was cut), the original Stage 2 and ship commits, the merged PR's diff and file list, its test files (the paths this stack calls tests) with their final content — the **hidden tests** — and the human review comments (bots and the PR author left out, as in the scorecard).

**One run.** The clone is reset to the base commit, with every later ref, tag, worktree and reflog removed and `origin/main` pointed at the base, so nothing newer — the PR that solved the task included — is reachable. The arm's setup is laid over the clone's `.claude/`. The plan (boxes unticked), the task text and a minimal state file go into the clone's `docs/plans/`, and `claude -p "/implement-plan <ID>"` runs headless with `suites/ship/system.md` appended to the system prompt: no drift check, no questions, no commit, PR or push, stop after `verify.sh full`. On top of the usual layers, `gh` is refused outright (`EVAL_GH_OFFLINE`), `git fetch/pull/clone` are refused (`EVAL_NO_FETCH`), and Read/Edit/Write into your main checkout and into `~/repos/demo-crm-worktrees` are denied — except the `node_modules` the clone borrows by symlink. Runs go one at a time.

**Scoring, per run and once for a historical A:**

1. **Hard gates.** The run's last `verify.sh full` verdict, counted as PASS only if its tree is in the clone's verify stamps (so an edit after verify does not count); otherwise `verify.sh full` is rerun in the clone. A historical A uses the verdict its state file recorded. `code-rules.sh --diff` over the candidate, using **today's** setup for every arm, so both are measured with one ruler. Hand edits to a generated path (the paths the setup's hooks guard) are counted from the transcript.
2. **Hidden tests.** In a scratch worktree of the candidate, the candidate's own test changes go back to the base and the merged PR's tests are laid over it (so a broken test of its own cannot hide the result), then today's `verify.sh tests all` runs. Per file: passed, failed (the failing log names it) or unattributed. When the failing lines say a name cannot be found, the report says **names differ** — the hidden tests do not compile against this implementation — not that its behaviour is wrong.
3. **Blind judge** (`suites/ship/judge.md`, `--judge-model`, default sonnet, read-only on the base commit). It gets the task, the plan, the human comments with path, line and hunk, and the two diffs as X and Y in random order. For every human comment: does it still apply to X, to Y? For every acceptance criterion it extracts from the task: met by X, by Y? And scope creep for each.

**Report.** Per task and arm: verify verdict, code rules, hidden tests, **human comments repeated** (the headline: lower is better), acceptance criteria met, scope creep, lines, cost and wall time; per comment and criterion, the judge's verdict for each arm.

**Cost.** Several dollars per run for a few-hundred-line task at list prices, plus $1–2 per judge call; a historical A costs nothing. Cap: `--max-cost-usd`, default 30. `resume` continues where it stopped; finished runs and scores are kept.

**Caveats.**

- One run is noisy. A skill run is not deterministic; the report says so when `--runs` is 1. Use 2+ before acting on a small gap.
- A historical A is the setup **as it was then**, and the default `historical` commit already includes the self-check rounds `/deliver` ran after Stage 2, which B does not get. That biases toward A; `--a historical:stage2` compares like with like.
- The human comments were made on the original PR, partly on commits after the ship commit, so some point at code A never had.
- Hidden tests depend on names. An implementation that is right but names something differently fails them; that is why "names differ" is reported apart.
- A task whose `verify.sh full` needs a running service (a database the tests hit) fails verify unless that service is up. The plan is today's local file, which the original run ticked and may have edited.
- The leak guard hides refs, not objects: a run that went digging in the object store, or read your main checkout through Bash, could still find the merged code.
- Check before the first run: the clones trusted (`--dry-run` says so), and no `/deliver` worktree for that task left in `~/repos/demo-crm-worktrees`.

## Nothing is posted

An eval run must never write to GitHub. Four layers, each enough on its own for `/review-pr`:

1. **Shims** — `shim/gh` and `shim/git` go first on `PATH` (and are put back first after your zsh profile loads, via a wrapper `ZDOTDIR`). `gh` passes only an allowlist of reads; `gh api` passes only as GET, a GraphQL mutation is refused; `git push` is refused. Both fail closed. `test-shims.sh` proves every write path is blocked — run it after any edit to a shim.
2. **Preflight** — before the first real run, a cheap run in each arm must call the shims from the Bash tool. If it does not, nothing runs.
3. **Deny rules** for `gh pr review|comment|merge|edit|…`, `gh issue comment|create` and `git push` are passed with `--settings`, and every MCP server is off (`--strict-mcp-config`, claude.ai connectors disabled).
4. **Headless** — `/review-pr` posts only after you reply to its report; in `claude -p` nobody replies, so its posting step never starts.

The report lists every blocked write attempt per run, so a skill that *tries* to post is visible.

## What makes the comparison fair

- **Frozen PR.** `snapshot` freezes each PR once into `~/.demo-crm-skill-evals/snapshots/<N>/`: the commit, its diff and file list, and the human review comments. A PR that has human review comments is frozen at the commit the first review targeted; a PR without comments, at its head (`--at <sha>` overrides). Every run, of both arms, on every day, reviews that same commit.
- **No review comments visible.** The run sees the PR as it was before anyone reviewed it — the shim serves the frozen diff and returns no review or issue comments. Otherwise the pipeline's dedup rule would drop exactly the findings the humans made. A read the snapshot does not cover is logged as `LEAK-RISK` and flagged in the report.
- **One clone per arm**, not a worktree: `pr-reviewer` reads `.claude/` from the *main checkout* (`git rev-parse --git-common-dir`), so a worktree would review with your main checkout's setup whatever the arm says. The clones live next to this repo, in `<repo>-evals/a` and `b`, are reused across runs (same path ⇒ same per-path state), reset to `origin/main` with the arm's setup laid over the tracked `.claude/`, and borrow the app `node_modules` from your checkout. Their auto-memory is cleared at the start of every eval and anything a run writes there is deleted after it.
- **Interleaved order.** Run 1 goes A then B, run 2 B then A, and so on, so time-of-day drift does not favour one arm.
- **Blind judge.** All findings of a PR, from both arms and every run, are pooled, shuffled and renamed `X1…Xn`; the judge never sees which arm produced which. It groups them into issues, grades each `valid / invalid / unsure` against the code — with read-only access to the whole repo at the frozen commit — and matches them to the human comments.

## Reading the report

`~/.demo-crm-skill-evals/runs/<stamp>-<suite>-<a>-vs-<b>/report.html` (and `summary.md`, also printed).

| Metric | Meaning |
|---|---|
| Valid / invalid / unsure issues per run | distinct issues after grouping, by verdict |
| Precision | valid ÷ (valid + invalid) — how much of what it says is right |
| Human-comment recall | share of the actionable human comments it caught — only for PRs that had them |
| Stability | mean Jaccard overlap of the issue sets between an arm's own runs — how repeatable it is |
| Only A / only B / both | per PR, every issue with how many runs of each arm found it |

**Read differences against the noise.** A skill run is not deterministic. If B beats A by less than the spread between A's own runs, nothing changed. Three runs per arm is the minimum; to measure the noise floor itself, run the same version against itself (`--a local --b local`).

**Ground truth caveat.** Human comments are only as good as the review that produced them, and a review that was itself posted by `/review-pr` measures the old skill against itself. Pass those authors with `--gt-exclude` (or freeze a PR whose review was written by hand).

**Findings extraction.** The report's numbered `**N. path:line**` findings are parsed directly; any other layout falls back to a cheap model pass (haiku) that lists the findings, which costs a few cents and is marked `llm` in the run's result.

## First run, once per clone

Claude Code ignores a workspace's `.claude/settings.json` permissions until the workspace is trusted. The preflight stops and says so the first time; then, once each:

```bash
cd <repo>-evals/a && claude    # accept the trust dialog, /exit
cd <repo>-evals/b && claude
```

and `eval.sh resume <run-dir>`.

## Constraints

- One eval at a time (the clones are shared; a lock enforces it).
- A review worktree `~/repos/demo-crm-worktrees/pr-<N>` can exist only once. If your own `/review-pr <N>` holds it, that PR is skipped with a message; finish yours and `resume`.
- Cost: a `/review-pr` run on a mid-sized PR is several dollars. 3 PRs × 3 runs × 2 arms = 18 runs. Set `--max-cost-usd`; a stopped run resumes where it stopped.
- Needs `python3` (standard library only), `gh`, `git`, `jq` and `claude` on `PATH`; `kit:` arms also need `node`.

## Adding a suite

`suites/<name>/suite.json` (prompt template with `{case}`, disallowed tools, timeout, extractor) and `judge.md` (the grading prompt; `{PROJECT}`, `{DIFF}`, `{GROUND_TRUTH}`, `{FINDINGS}` are filled in). Two case kinds exist: `pr` (review-pr, parsed by the `/review-pr` report extractor) and `ticket` (ship: `system.md` is appended to the system prompt, and `judge.md` gets `{PROJECT}`, `{TICKET}`, `{PLAN}`, `{COMMENTS}`, `{DIFF_X}`, `{DIFF_Y}`). A suite for another skill adds its extractor to `eval.py`.
