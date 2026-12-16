# Reading a Jira task's attachments

Shared by `/plan-task` (Step 1) and `/deliver` (planning stage). Not a skill.

The Atlassian MCP returns the ticket's text and its attachment **metadata**, never
the pixels. A screenshot is normative (`/plan-task`: "the ticket is the spec"), so
a plan written from the text alone misses exactly what the reporter drew. The
images are read through **Claude in Chrome** — the developer's own Chrome, which
is already signed in to Jira. This runs on every task with attachments, without
being asked: nobody should have to tell the loop "use the Chrome extension".

## 1. List what there is

From the Jira MCP's issue read (`<% tracker.mcp_get %>`, or the Atlassian MCP's
`getJiraIssue` — whichever this session has; request the `attachment` field, the
compact view leaves it out):

- every entry of `fields.attachment`: `id`, `filename`, `mimeType`, `content` URL;
- every image embedded in the description and in comments (ADF `media` /
  `mediaSingle` nodes, or wiki `!name.png|…!`) — these are attachments too and
  appear in the same list by filename.

No attachments → skip the rest of this file. Do not load the Chrome tools.

## 2. Open them in Chrome

Load the tools in **one** call:

`ToolSearch select:mcp__claude-in-chrome__tabs_context_mcp,mcp__claude-in-chrome__tabs_create_mcp,mcp__claude-in-chrome__navigate,mcp__claude-in-chrome__computer,mcp__claude-in-chrome__get_page_text,mcp__claude-in-chrome__tabs_close_mcp`

1. `tabs_context_mcp`, then `tabs_create_mcp` — always a new tab, never one of
   the developer's.
2. For each **image** (`image/*`): `navigate` to its `content` URL from §1, as
   returned — never build it by hand. The browser renders the image itself — no Jira chrome, no lightbox. Read it with
   `computer` → `screenshot`, and `zoom` into any region whose text is too small
   to read with certainty (tables, settings matrices, field labels). Never guess
   a label you could not read; zoom until you can.
3. For a **PDF**: navigate to it the same way and read it with `get_page_text`,
   falling back to screenshots page by page.
4. **xlsx / docx / csv / anything else**: the browser downloads instead of
   rendering. Do not open it. See §4.
5. Close the tab when done.

The session is the developer's: if the attachment URL lands on a login page, a
403 or an Atlassian error, **never log in**. Treat it as §4's "could not read".

Read-only: never click edit, comment, transition or anything else on the issue.

## 3. Write down what each one says

The implementer, tester and reviewer agents never see the images — the plan is
their only copy. In the plan's `## Attachments` section, one entry per file:

```
### <filename> (<where it is referenced: description / comment by X>)
<what it shows, transcribed: every field label, column, value, button text and
arrow the reporter drew, in the original language, plus one line on what it is
asking for>
```

A settings matrix becomes a table; a mock-up becomes the list of its elements in
order; a "before" screenshot of a bug becomes the exact wrong value and where it
shows. Transcribe — don't summarise away detail that the code has to match.

## 4. What could not be read

- **Interactive `/plan-task`**: say which files and why in the Summary, and ask
  for them (the user can drop a file into the chat or run Chrome).
- **`/deliver`**: if the Chrome extension is not connected, or an image could not be
  read, **stop** with a stop record (`stop.reason=attachments-unread`, naming the
  files; see `.claude/skills/shared/stop-record.md`). Planning past a screenshot that is the spec is how a run builds the
  wrong thing confidently. The one exception is a non-image file (xlsx, docx)
  the description does not refer to: list it under Open Questions and continue.
  A spec file the description does refer to also stops the run — it is the
  single source of truth and cannot be guessed.
