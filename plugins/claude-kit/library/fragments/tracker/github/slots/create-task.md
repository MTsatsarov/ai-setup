---
name: create-task
description: Draft a GitHub issue from a free-text description of a feature or bug, get it approved, then create it with gh — type label, assigned to you, open questions posted as a comment. Writes the draft to a file first so the wording is reviewable before anything is published.
argument-hint: type:"Task|Bug|Story" [lang:"en"] <description of the work>
---

# /create-task — Draft, Approve, Create

The on-ramp to the loop. `/plan-task <number>` picks up the issue it creates.

## Parameters

| Parameter | Required | Default | |
|---|---|---|---|
| `type` | yes | — | `Task`, `Bug` or `Story`, as `type:"<value>"` |
| `lang` | no | `en` | language of the title, description, criteria and questions, as `lang:"<code>"`. Section headings stay in English |
| (rest) | yes | — | free-text description of the feature or bug |

If `type` is missing, ask for it before doing anything else.

## Step 1 — Research before you ask

List every ambiguity, missing acceptance criterion and unclear scope edge in the
description. Then split the list:

- **A question research can settle is not a question.** Does the API or package
  exist, what does the current code do, is there already a setting for this —
  fetch first (`git fetch origin <% project.base_branch %>`; the local tree is
  often behind) and look on `origin/<% project.base_branch %>`. Write the finding
  into the description as a recommendation with its evidence.
- **A teammate's doubt quoted in the description** gets the same treatment:
  check the claim at source, and say both whether it is accurate and whether its
  conclusion still holds.
- Only **human calls** — product scope, ownership, client needs — stay under
  Open Questions. Do not resolve those by guessing; an assumption written down
  can be corrected by whoever reads the issue.

## Step 2 — Draft to a file first

Derive a kebab-case slug from the summary (`date-range-filter-offer-listing`) and
write `<% project.plans_dir %>/../tasks/<slug>.md`:

```markdown
---
type: Task
summary: Add date range filter to offer listing
---

## Summary
2–3 sentences: what, and for whom.

## Detailed Description
<% each areas %><% unless .is_tests %>
### <% .label %>
What must happen here — behaviour, rules, validation, edge cases, data flow.
<% end %><% end %>
## Acceptance Criteria
- [ ] observable, behavioural criterion

## Open Questions
- human call that blocks a decision
```

- **Describe the work, never list files.** The plan picks the files; the issue
  states the requirement, and a file list goes stale the day it is written.
- **No unit-test criteria** in Acceptance Criteria — only what a user or a caller
  can observe. Tests are the loop's definition of done, not the requester's.
- Drop a `###` area that clearly does not apply.

A file, not a direct `gh issue create`, because an issue is read by other people
and its wording is the requirement. Drafting into the terminal means the only
reviewable copy is one scroll away from being lost.

## Step 3 — Wait for approval

Print the file path and the draft, and end the turn with:

```
Reply: **create** · **edit** (say what to change, or edit the file) · **cancel**
```

**Never create the issue without an explicit reply.** Creating one is
outward-facing: watchers get notified, and closing it afterwards does not
un-notify them. On **edit**, re-read the file — the user may have changed it
directly — apply the change, and ask again.

## Step 4 — Create

Re-read the draft file; it is the source of truth, not your memory of it. Take
`type` and `summary` from the frontmatter, and the body from `## Summary` through
`## Acceptance Criteria`, dropping empty sections. **Open Questions are not part
of the body** — they go in a comment, so answering them never edits the
requirement.

Write the body to a temp file and pass it with `--body-file` — never inline it:
backticks and `$` in markdown break shell quoting.

```bash
TYPE=task   # task | bug | story — the frontmatter type, lowercased
gh label list --search "type:$TYPE" --json name --jq '.[].name' | grep -qx "type:$TYPE" \
  || gh label create "type:$TYPE" --description "Created by /create-task"
gh issue create --title "<summary>" --body-file "$BODY_FILE" \
  --label "type:$TYPE" --assignee @me
```

`gh issue create` prints the issue URL; the number is its last path segment.
Leave GitHub's default labels (`bug`, `enhancement`, …) alone — do not apply
them, do not delete them.

## Step 5 — Post the open questions

If `## Open Questions` has content, post it as the first comment:

```bash
gh issue comment <number> --body-file "$QUESTIONS_FILE"
```

## Step 6 — Report

```
Issue:  [#<number> <summary>](<url>)
Type:   <type>
Open questions: <n> (posted as a comment) | none

Next: /plan-task <number>   ·   /loop /deliver <number>
```
