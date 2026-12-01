---
name: trace-ticket
description: Explains why a piece of code exists by tracing it back to the pull request that introduced it. Walks the line history, resolves each commit to its PR (squash subject, then the GitHub API) — then reports what the record actually says, separating traced facts from quoted rationale from its own inference. Use when the user says "/trace-ticket", "why does this code do X", "why is this here", "where did this logic come from", "which ticket added this", "who asked for this", "is this intentional", "was this deliberate", "what was the reason for this check", or is preparing an answer to a question about existing behaviour.
argument-hint: '<file:line | file:start-end | "symbol or snippet" | free-text question>'
---

# /trace-ticket — why does this code exist?

Someone asks why the code behaves the way it does. The answer is usually recorded
somewhere — a PR description, a review thread — and this skill's job is to
find it and quote it, **not** to reconstruct a plausible-sounding reason from the code.

This project tracks no tasks in a tool, so the trail ends at the pull request: the walk is
`line → commit → PR`, and the PR description and its review thread are the whole record.

```
/trace-ticket src/orders/order.service.ts:214
/trace-ticket src/orders/order.service.ts:120-140
/trace-ticket "applyGracePeriod"
/trace-ticket why do expired subscriptions get a grace period?
```

## Steps

### 1. Resolve the target to a file and line range

- `file:line` or `file:start-end` — use directly.
- A symbol, method name or pasted snippet — `Grep` for it, pick the definition, and take the
  enclosing block's line range.
- A behaviour question with no code anchor — find the code first (grep for the feature name, a
  user-facing string, a permission constant). Only if that fails, skip to §5.

**Give a range, not the whole file.** A range is the difference between one answer and sixteen.
Tracing a whole file returns every change that ever touched it, which answers nothing.

### 2. Run the tracer

```bash
.claude/scripts/trace-ticket.sh . <file> <start>-<end>
```

It emits one JSON object. The fields that matter:

| Field | Meaning |
|---|---|
| `introducedBy` | the commit that first wrote these lines — **usually the answer** |
| `lastChangedBy` | the most recent commit to touch them — often a different change |
| `prs` / `prUrls` | every PR the range touches, de-duplicated, with links — **use these, never build a URL by hand** |
| `prOnly` | commits that reached a PR but no task id — the PR body is the evidence |
| `unresolved` | commits that reached nothing |
| `rootCommit` | the repository's first commit — the generated starting point, not a decision |
| `confidence` | per commit: `high` (task id found), `pr-only`, `none`; `skip` for merges of `main` into a branch |
| `ghAvailable` | `false` means no `gh` or no GitHub remote: only commit messages were read |

Never re-run `git blame` or `gh` yourself to double-check it. The script already walked the
history, batched the API calls and cached the result; repeating it by hand costs tokens and adds
nothing.

### 3. Read the PR — it is primary evidence, not a stepping stone

```bash
gh pr view <n> --json title,body
```

A PR body written by `/pr` carries the rationale, the open questions and the verification. **For
"why does this exist?" the PR body often answers better than the task does.** Read it before
deciding the record is thin.

### 4. There is no task to fetch

This project tracks no tasks in a tool, so the trail ends at the PR. **Say so in the answer** —
"no tracker is configured, so the record ends at PR #<n>" — rather than leaving the reader to
wonder whether a ticket was looked for and missed.

### 5. Widen only if the record is thin

In order, stopping as soon as you have the answer:

- `gh pr view <n> --comments` — review threads record why an approach was chosen
- the commits inside the PR (`gh pr view <n> --json commits`) — their messages sometimes carry
  the reasoning the squash subject dropped
- `lastChangedBy` and the other PRs in `prs` — a later change may state the reason the first one
  did not

### 6. Report

Three sections, always in this order, always labelled:

```
**Traced**
  `<file>:<lines>`
  → `<short-sha>` "<subject>" — <author>, <date>
  → PR [#<n>](<prUrl>) "<title>"
  Confidence: <pr-only|none> (resolved via <source>) — no tracker configured

**Stated**  — quoted from the record, nothing else
  PR [#<n>](<prUrl>): "<quote from the PR body or a review comment, with author and date>"

**Inferred** — my reading of the code, not from the record
  <the mechanism, and what it implies>
```

**Every PR number in the answer is a clickable link, everywhere it appears** — take the URLs from
the script's `prUrls`.

## The rule that matters

**Never invent a rationale.** Handing someone a confident, made-up reason is worse than telling
them the reason was not written down.

- If the record says what was built but not why, say
  **"no rationale recorded — the record says what was built, not why"**, then give the code
  reading under **Inferred** and stop.
- If the range resolves only to `prOnly`, say the task id was never recorded and quote the PR.
- If it resolves to `rootCommit`, say **"this came with the project's first commit — the generated
  starting point, not a decision anyone recorded"**. That is a complete answer, not a failure.
- If `unresolved`, say so. Do not guess.

Anything you did not read in the PR or a comment belongs under **Inferred** —
never under **Stated**.

## Notes

- Read-only. Never commits, never pushes, never edits the PR.
- The script batches through GraphQL past a handful of commits and memoises
  `sha → PR → task ids` in `.git/trace-ticket-cache.tsv` (a merged commit's PR never changes, so
  entries never go stale). `TRACE_NO_CACHE=1` disables the memo.
- Degrades without `gh`: commits whose subject carries a `(#N)` squash marker still resolve; `ghAvailable: false` says so in the output.
