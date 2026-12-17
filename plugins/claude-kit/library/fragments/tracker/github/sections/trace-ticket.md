### 4. Fetch the issue

`gh issue view <n> --json number,title,body,state,labels,author,createdAt,url` for the number on
`introducedBy`, then `gh issue view <n> --comments`. Rationale lives in comments far more often
than in the description: the description says what to build, the comments say why it changed.

Fetch each number when a PR names several. Take every link from the script's `ticketUrls`
(`<repo>/issues/<n>`, filled from the `origin` remote) rather than building one. Issue and PR
numbers share one sequence on GitHub, so never assume a bare `#N` in a commit or PR body is an
issue — the script only takes a number after a closing keyword, an `/issues/` link or the
`[N]` title prefix, and anything else you spot by eye is a **candidate** until `gh issue view`
confirms it is an issue.

### 5. Widen only if the record is thin

In order, stopping as soon as you have the answer:

- the issues it links to or that link to it (`#N` references in its body and comments, and
  the "mentioned in" timeline: `gh api repos/<owner>/<repo>/issues/<n>/timeline --paginate
  --jq '.[] | select(.event=="cross-referenced") | .source.issue | {number, title, html_url}'`)
- its milestone, if it has one — the broader intent it was cut from
- `gh pr view <n> --comments` — review threads record why an approach was chosen
- **last resort**, and only if the above found nothing: a date-bounded search, never an
  unbounded one:

  ```bash
  gh search issues --repo <owner>/<repo> --limit 20 \
    --created "<introducedBy.date minus 90d>..<introducedBy.date plus 14d>" \
    "<identifiers, feature names, user-facing strings>"
  ```

  Present whatever comes back as **candidates**, never as the answer.

### 6. Report

Three sections, always in this order, always labelled:

```
**Traced**
  `<file>:<lines>`
  → `<short-sha>` "<subject>" — <author>, <date>
  → PR [#<n>](<prUrl>) "<title>"
  → issue [#<n>](<ticketUrl>) "<title>" (<open|closed>)
  Confidence: <high|pr-only|none> (resolved via <source>)

**Stated**  — quoted from the record, nothing else
  issue [#<n>](<ticketUrl>): "<quote from the description or a comment, with author and date>"
  PR [#<n>](<prUrl>): "<quote from the PR body or a review comment>"

**Inferred** — my reading of the code, not from the record
  <the mechanism, and what it implies>
```

**Every issue and PR number in the answer is a clickable link, everywhere it appears** — not
only under Traced. Always say "issue #N" or "PR #N", never a bare "#N": on GitHub the two
share a sequence, and the reader cannot tell them apart.
