### 4. Fetch the issue

Resolve the cloud id and site once with the Atlassian MCP (`getAccessibleAtlassianResources` —
its `url` is the site, e.g. `https://acme.atlassian.net`), then `getJiraIssue` for the key on
`introducedBy` — **with comments**. Rationale lives in comments far more often than in the
description: the description says what to build, the comments say why it changed.

Fetch each key when a PR names several. Jira links depend on the site, so the script cannot know
them on its own — once you have the site, re-run it with the link shape and take every URL from
its output:

```bash
TRACE_TICKET_URL="<site>/browse/{id}" .claude/scripts/trace-ticket.sh . <file> <start>-<end>
```

The second run is served from the cache — no API calls.

### 5. Widen only if the record is thin

In order, stopping as soon as you have the answer:

- the issue's parent or epic — the broader intent the issue was cut from
- `issuelinks` — a linked bug or follow-up often carries the reasoning
- `gh pr view <n> --comments` — review threads record why an approach was chosen
- **last resort**, and only if the above found nothing: a date-bounded JQL search with
  `searchJiraIssuesUsingJql` and `maxResults: 20`. Never an unbounded one:

  ```
  project = <the key prefix> AND created >= "<introducedBy.date minus 90d>"
    AND created <= "<introducedBy.date plus 14d>"
    AND text ~ "<identifiers, feature names, user-facing strings, permission names>"
  ```

  The date bound is what keeps this affordable — it cuts thousands of candidates to a few dozen
  before the text filter runs. Present whatever comes back as **candidates**, never as the answer.

### 6. Report

Three sections, always in this order, always labelled:

```
**Traced**
  `<file>:<lines>`
  → `<short-sha>` "<subject>" — <author>, <date>
  → PR [#<n>](<prUrl>) "<title>"
  → [<KEY>](<ticketUrl>) "<summary>" (<status>)
  Confidence: <high|pr-only|none> (resolved via <source>)

**Stated**  — quoted from the record, nothing else
  [<KEY>](<ticketUrl>): "<quote from the description or a comment, with author and date>"
  PR [#<n>](<prUrl>): "<quote from the PR body or a review comment>"

**Inferred** — my reading of the code, not from the record
  <the mechanism, and what it implies>
```

**Every issue key and PR number in the answer is a clickable link, everywhere it appears** — not
only under Traced — so the reader can open it without copying a key into a search box.
