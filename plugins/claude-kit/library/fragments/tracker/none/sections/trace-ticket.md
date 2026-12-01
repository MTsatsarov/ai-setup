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
