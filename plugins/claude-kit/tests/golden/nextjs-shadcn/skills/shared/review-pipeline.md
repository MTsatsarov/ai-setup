# Shared: Review Pipeline

**This is not a skill** — it is the review engine. The `pr-reviewer` agent
executes it on behalf of `/self-check`, `/pr-self-check` and `/review-pr`; they
differ only in what they do with the findings.

## Why a second pass exists at all

`.claude/scripts/verify.sh` proves the code **builds, lints and passes its
tests**. It has no opinion about whether the code is *correct*. All of these
pass the gate and none of them are acceptable:

- a new endpoint with no permission check
- a read that forgot the soft-delete filter
- a field added to the API and not to the client that consumes it
- logic that is simply wrong in a way the new tests also assume

This pipeline asks the question the gate cannot: **is it right?**

## Three contracts

**Output.** A flat list of findings. No severity tiers, no labels. Each finding
records `path`, `line` (the NEW side), an optional `start_line`, the quoted
problematic code, and the rule it violates named as `skill: rule` — for example
`backend-code-quality: soft-delete filter`. How findings are *phrased* is the
calling skill's concern, not the pipeline's.

**Completeness.** The pipeline alone determines the finding set. The same change
must yield the same findings regardless of which skill invoked it, and
regardless of who wrote the code — **reviewing your own work is held to the
identical standard, and is not a reason for leniency**. The calling skill
phrases and routes findings; it never filters, softens, or skips them.

**Worktree.** The pipeline never removes a worktree, whether it created it or
was handed it. Removing it is the caller's job, and only after the caller is
done with it. The main checkout is never touched — no branch switch, no stash.

## Dispatch — how a calling skill runs this pipeline

**A calling skill never executes this pipeline inline.** It runs the review in
four mechanical steps around one or more `pr-reviewer` agents (Agent tool,
`subagent_type: pr-reviewer`). The reviewer must start from a clean context; the
steps around its judgement are done by `.claude/scripts/review-plan.sh`, so they
are the same on every run.

**D1. Prepare.** From the main checkout:

```bash
.claude/scripts/review-plan.sh prepare <PR>                           # a PR, in a fresh review worktree
.claude/scripts/review-plan.sh prepare <PR> --worktree <path>         # a PR worktree the caller has edited
.claude/scripts/review-plan.sh prepare --working-tree <path>          # an uncommitted change, as it stands
.claude/scripts/review-plan.sh prepare --working-tree <path> --base HEAD   # only what this run added
```

It checks the PR out in a detached worktree (or takes the caller's, uncommitted
fixes included), sets up the LSP dependencies, lists every reviewable file and
diff hunk, runs `review-lint.sh` over the added lines, and splits a large change
into shards. It prints `DIR`, `WORKTREE` and `SHARDS`. `--base HEAD` is for a
run that started from a clean tree: reviewing ten thousand lines to find the
fifteen hundred this run produced is not more thorough, it is less.

**D2. Dispatch** `SHARDS` agents **in one message**, so they run in parallel —
one for a change under 30 files and 1500 changed lines, up to four above it. The
brief, verbatim — fill the placeholders, add nothing:

```
Review the change prepared in <DIR>. Main repo: <absolute main checkout path>.
shard <k>/<SHARDS>
```

Do **not** add the task id, the plan, the change's purpose, which skill is
asking, that the change is the caller's own, what an earlier round fixed, or any
instruction to focus on or skip something. Each of those changes the finding
set, and the Completeness contract forbids that. Resolve the main checkout with
`dirname "$(git rev-parse --path-format=absolute --git-common-dir)"`. Each agent
writes `<DIR>/out-<k>.md` and returns one line.

**D3. Check coverage:** `.claude/scripts/review-plan.sh check <DIR>`. It proves
every hunk has a coverage line and every lint row an answer, and that no
`certain` lint row was rejected. On exit 3 it has written the gaps: dispatch
**one** more agent with the same brief and `shard gaps` in place of the `shard`
line, then run `check` again. Gaps left after that are not retried — they go
into the merged list under `## Not covered`, and the calling skill shows them to
the user as hunks no reviewer saw. Never present a review with gaps as complete.

**D4. Merge:** `.claude/scripts/review-plan.sh merge <DIR>` writes
`<DIR>/findings.md` — the agents' findings and the kept lint rows, numbered in
file order, under a `## Change` header with `pr`, `title`, `headRefName`,
`baseRefName` and `worktree`. Read that file: it is the finding list. The caller
takes it as it is — it phrases and routes the findings, it never re-reviews,
adds to or drops from them.

**Cleanup** is the caller's, when it is done: `rm -rf <DIR>` always, and
`git worktree remove --force <WORKTREE>` only for a worktree `prepare` created
(plain `prepare <PR>`). Never remove a worktree you handed in.

## Step 0 — The code under review

`<DIR>` is the review dir in the brief. `$WORKTREE` is the `worktree` row of
`<DIR>/meta.tsv` and `$BASE` its `base` row. The change is already checked out
there with its dependencies set up — never remove, re-fetch or recreate it, and
never write inside it. Run every command against `$WORKTREE`.

## Step 1 — Establish the change set

**Your files** are the ones your shard names (`<DIR>/shard-<k>.files`, or
`<DIR>/gaps.files` for `shard gaps`). Review only those, but against the whole
worktree: grep, LSP and reuse searches range over everything. Read each one's
diff from the worktree — it includes uncommitted changes, which `gh pr diff`
would not:

```bash
git -C "$WORKTREE" diff "$BASE" -- <file>     # a tracked file
cat "$WORKTREE/<file>"                         # an untracked file: all of it is new
```

**Your hunks** are the rows of `<DIR>/hunks.tsv` for your files, and **your lint
rows** the rows of `<DIR>/lint.tsv` for your files (columns: id, certainty, path,
line, rule, message, code). With `shard gaps`, only the hunks in `gaps.hunks`
and the rows in `gaps.lint` are yours.

`prepare` has already left out generated and vendored output, lockfiles, the
generated `.claude/` setup, and `docs/plans/**` /
`docs/qa/**`. Never read anything under the last two — not the
plan, not a fix plan, not a QA report: they carry the developers' reasoning, and
a review that knows why each line was written finds less.

## Step 2 — Classify changed files by area

- **Backend** — paths matching `^apps/api/`, owned by `backend-developer`
- **Tests** — paths matching `(^apps/api/test/|\.spec\.ts$|\.e2e-spec\.ts$)`, owned by `backend-tester`
- **Frontend** — paths matching `^apps/web/`, owned by `frontend-developer`

## Step 3 — Load the skills that govern what changed

This is what makes the review project-specific rather than generic. For every
area the change touches, read the relevant `.claude/skills/*/SKILL.md` **in
full** — they are the rules the findings cite. Always load the
`*-code-quality` skill for each area the change touches.

Read them from the main checkout, never from a review worktree: the worktree
holds the PR's version of the rules, and a PR that weakens a rule would then be
reviewed against its own weakened rule.

## Step 4 — Review the change against those skills

Every finding must name the rule it violates. A finding you cannot attribute to
a rule in a skill file, to a correctness bug, or to a test gap is an opinion —
and opinions are what make a review unactionable.

Beyond the skills, these are always in scope:

- **Correctness.** Off-by-one, wrong operator, an inverted condition, an
  unhandled null, a swallowed error.
- **Tests that cannot fail.** An assertion that holds regardless of the code
  under test is worse than no test: it reports success forever.
- **Logic changed with no test.** Backend behaviour with a decidable outcome and
  no test covering it is a finding.
- **Reuse.** When the change reimplements something that exists, **name the
  exact existing thing** — a finding that says "this probably exists somewhere"
  cannot be acted on.
- **Scope.** Changes unrelated to the stated task, and debug leftovers.

**Lint rows — answer every one.** `review-lint.sh` has already swept your added
lines for the rules a regex decides, and `lint.tsv` holds every hit. Do not
report these as findings — answer each row under `## Lint` in your output, and
the merge turns every kept row into a finding. A `certain` row is `kept`, or
`covered:` by an existing PR comment that makes the same point; it is never
rejected. A `candidate` row is the spot the regex found for a rule it cannot
decide alone — keep it when the rule is broken there, reject it with the reason
when it is not. The rules the script sweeps:

- certain, from `.claude/hooks/code-rules.sh`: `backend-ts-suppress` `backend-any` `backend-as-unknown-as` `backend-focused-test` `frontend-ts-suppress` `frontend-any` `frontend-as-unknown-as` `frontend-focused-test` `ui-raw-button`
- review-only: `backend-console` (certain) `frontend-console` (certain) `frontend-relative-import` (candidate)

A violation of one of these rules that the regex missed — a different spelling,
a line it cannot match — is still yours to report as a finding. A line already
in `lint.tsv` for the same rule is not: answer the row.

**Coverage — one line per hunk.** Write each hunk's coverage line under
`## Coverage` once you have reviewed it — `clean`, or the findings on it.
`review-plan.sh check` compares the lines with `hunks.tsv`, and any hunk without
one is sent to another agent as unreviewed. The line is a claim that the hunk
was read; never write one for a hunk you did not read.

## Step 5 — Cross-cutting concerns

Check the seams, which are where single-file review is blind:

- a shared type or contract changed on one side only
- a permission added to one layer and not enforced in another
- a schema change with no matching migration
- user-facing strings added in one locale only
- separation of concerns: an area reaching into another area's responsibilities

## Step 6 — Impact analysis

For each changed shared symbol, use LSP `findReferences` and check that every
caller still holds. Skip this entirely for purely additive changes with no
existing callers — it is the most expensive step here and it finds nothing on
those.

## Step 7 — Known noise, never reported

- Anything `verify.sh` already reported as a failing step. That is the gate's
  job, and duplicating it doubles the finding count for one problem.
- Editor or LSP diagnostics the project's own compiler does not produce. The
  verdict block is the authority.
- **Stale incremental typecheck state.** `tsc` reuses `tsconfig.tsbuildinfo`
  between runs, and stale state produces errors that do not exist in the source
  — most often a duplicate-type complaint about a file nobody touched. Two runs
  of the identical command minutes apart can disagree. `verify.sh` deletes the
  file before typechecking for exactly this reason; if you see such an error
  outside the gate, delete it and rerun before believing it.
