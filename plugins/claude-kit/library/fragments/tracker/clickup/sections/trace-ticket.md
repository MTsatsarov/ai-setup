### 4. Fetch the task

`clickup_get_task` for the id on `introducedBy`, then `clickup_get_task_comments` — plus
`clickup_get_threaded_comments` for the replies. Rationale lives in comments far more often than
in the description: the description says what to build, the comments say why it changed.

Fetch each id when a PR names several. Take every link from the script's `ticketUrls`
(`https://app.clickup.com/t/<id>`) rather than building one.

### 5. Widen only if the record is thin

In order, stopping as soon as you have the answer:

- the task's parent task — the broader intent it was cut from
- its linked tasks and dependencies — a linked bug or follow-up often carries the reasoning
- `gh pr view <n> --comments` — review threads record why an approach was chosen
- **last resort**, and only if the above found nothing: `clickup_search` for the identifiers,
  feature names or user-facing strings, limited to tasks created between
  `<introducedBy.date minus 90d>` and `<introducedBy.date plus 14d>`. Never an unbounded search.
  Present whatever comes back as **candidates**, never as the answer.

### 6. Report

Three sections, always in this order, always labelled:

```
**Traced**
  `<file>:<lines>`
  → `<short-sha>` "<subject>" — <author>, <date>
  → PR [#<n>](<prUrl>) "<title>"
  → [<task id>](<ticketUrl>) "<name>" (<status>)
  Confidence: <high|pr-only|none> (resolved via <source>)

**Stated**  — quoted from the record, nothing else
  [<task id>](<ticketUrl>): "<quote from the description or a comment, with author and date>"
  PR [#<n>](<prUrl>): "<quote from the PR body or a review comment>"

**Inferred** — my reading of the code, not from the record
  <the mechanism, and what it implies>
```

**Every task id and PR number in the answer is a clickable link, everywhere it appears** — not
only under Traced.
