---
name: add-setup
description: Add a .claude/ setup to an EXISTING repository. Detects the stack from package.json, lockfiles, project files and folder layout, confirms the detected choices with the user, then generates CLAUDE.md, agents, skills, hooks and settings.json. Never modifies application code.
argument-hint: "[--force] — overwrite an existing .claude/ payload"
allowed-tools: Read, Write, Bash, Glob, Grep, AskUserQuestion
---

# Add a claude-kit setup to an existing repo

Same engine as `/claude-kit:new-project`, but the stack is **detected and confirmed**
rather than chosen from scratch. This never touches application code.

## Phase 0 — Preflight

```bash
KIT="${CLAUDE_PLUGIN_ROOT:-}"
[ -f "$KIT/scripts/resolve.mjs" ] || KIT=$(find ~/.claude/plugins/marketplaces -maxdepth 3 -type d -name claude-kit 2>/dev/null | head -1)
[ -f "$KIT/scripts/resolve.mjs" ] || { echo "cannot locate claude-kit — is the plugin installed?"; exit 1; }
echo "KIT=$KIT"
```

Use the resulting absolute path literally in every later command — each Bash call is a
fresh shell, so an exported variable will not survive.


```bash
pwd && ls -A && ls -A .claude 2>/dev/null
```

If `.claude/` already exists and `$ARGUMENTS` does not contain `--force`, stop and
report what is there. Overwriting someone's hand-written setup without asking is
not recoverable for them.

If `.claude-kit/answers.json` already exists, this repo was generated before — read it,
show the recorded answers, and offer to reuse them as the starting point. If
`.claude/.claude-kit-manifest.json` exists too, the right command is almost always
`/claude-kit:update-setup`: it keeps local edits, which a fresh render overwrites.
Say so and offer it before continuing here.

## Phase 1 — Detect

Look for evidence, and record which file each conclusion came from:

| Axis | Evidence to look for |
|---|---|
| `backend-framework` | `@nestjs/core` in a `package.json`; a `.csproj`/`.sln`; `Volo.Abp.*` packages |
| `orm` | `drizzle-orm` + `drizzle.config.ts`; `Microsoft.EntityFrameworkCore`; a `Migrations/` or `drizzle/` folder |
| `frontend-framework` | `next` + an `app/` directory; `react` + `vite.config.*` and no `next` (React/Vite SPA); `@angular/core` + `angular.json` |
| `ui-kit` | `components.json` + `tailwindcss` (shadcn); `@mui/material` (Material UI); `primeng` |
| `auth` | `passport`/`jsonwebtoken`; ABP account modules |
| `tracker` | task ids in recent commit messages (`git log --oneline -30`); `github` when they are issue numbers — `Closes #12`, `[12]` prefixes — or `gh issue list --limit 5` shows the repo actively uses Issues |

Useful sweeps:

```bash
find . -maxdepth 3 \( -name package.json -o -name '*.csproj' -o -name angular.json \) -not -path '*/node_modules/*'
git log --oneline -30 2>/dev/null
```

Check detected values against what the library actually supports:

```bash
cat "$KIT/library/axes.json"
```

### Also detect, and confirm rather than ask cold

| Field | Evidence |
|---|---|
| `github_user` | `gh api user --jq .login` |
| `base_branch` | `git symbolic-ref refs/remotes/origin/HEAD` (falls back to the current branch) |
| `repo` | `gh repo view --json nameWithOwner --jq .nameWithOwner` |
| `plans_dir` / `qa_dir` | an existing `docs/plans/` or `docs/qa/` in the repo |

These four are not cosmetic: `pr.sh` builds the branch name from `github_user`,
targets `base_branch`, and the artifact hook refuses pushes to it. A wrong guess
here produces a loop that fails at its first push.

**Ask whether to block new code comments** (`block_comments`, default `false`).
Nothing in a repo is evidence for it — a codebase with few comments may be a
habit, not a rule — so it is asked rather than detected.

**Ask whether to keep the setup private** (`private_setup`, default `false`). Yes when
the repository is read by people the setup is not for — a client's repo, an
open-source project. Evidence worth mentioning: a `.claude/` that is already
git-ignored, or a remote owned by an organisation other than the user's. Yes means
`.claude/` and `.claude-kit/` are excluded through `.git/info/exclude` (never a
committed `.gitignore`, which would itself name the setup), and commit messages, PR
text and review comments that name the setup are refused. If `.claude/` is already
tracked, say so: keeping it private means `git rm -r --cached .claude` in a commit
the user makes deliberately — never do it yourself.

**Ask whether to add the skill eval harness** (`evals`, default `false`). Yes
emits `.claude/evals/`: an A/B runner that replays `/review-pr` or a past `/deliver`
task under two versions of the setup (`local`, `ref:`, `pr:`, `kit:<path>`,
`dir:`), judges the outputs blind and reports, plus a `/deliver` rework scorecard.
Every run costs real model spend, so it is opt-in; it needs `python3`, `gh` and
`claude`.

**Ask whether to run builds in Docker** (`docker_builds`, default `false`). Yes
makes `verify.sh` run every build and lint step in a memory-limited container,
one at a time machine-wide; tests stay on the host. Mention it when the repo is
large (a big solution, a heavy frontend build) or the team runs several loops at
once — those are the cases it exists for. It needs Docker running for every
verify. Nothing in a repo decides this either, so ask.

**If the repo git-ignores `docs/plans/` or `docs/qa/`, say so.** The generated
setup treats them as visible-but-unstaged working artifacts, and an ignore rule
makes three shared files describe a mechanism the repo does not have.

## Phase 2 — Confirm every detection

Present findings with their evidence and confirm via `AskUserQuestion` — one question
per axis you are **not** confident about, and a single summary confirmation for the rest.

State detections as evidence, not conclusions: "`apps/api/package.json` depends on
`@nestjs/core`, so I read the backend as NestJS." If evidence is missing for an axis,
ask outright rather than guessing.

For any axis the library does not support, say so and stop — do not substitute the
nearest available option.

## Phase 3 — Generate

Identical to `/claude-kit:new-project` phases 2, 3, 4 and 6:

```bash
mkdir -p .claude-kit
# write .claude-kit/answers.json from the confirmed answers
node "$KIT/scripts/resolve.mjs" \
  --answers .claude-kit/answers.json --out .claude-kit/plan.json
node "$KIT/scripts/render.mjs" \
  --plan .claude-kit/plan.json --out .claude --clean
```

When `private_setup` is true, exclude the setup from git (every worktree shares
this file):

```bash
EX="$(git rev-parse --git-common-dir)/info/exclude"
for p in /.claude /.claude-kit; do grep -qxF "$p" "$EX" 2>/dev/null || echo "$p" >> "$EX"; done
```

Preview first when overwriting, so the user sees the blast radius before it happens:

```bash
node "$KIT/scripts/render.mjs" --plan .claude-kit/plan.json --dry-run
```

## Phase 4 — Reconcile with reality

The generated skills describe conventions — base CRUD service, shared audit columns,
folder layout. The repo may not have them yet.

Spot-check a few paths the skills reference and **report honestly** which exist and
which do not. Do not create them; do not quietly reword the skills to match the repo.
Offer to open follow-up work for the gaps.

## Rules

- `--force` overwrites `.claude/` only. `--clean` removes only files a previous render
  listed in `.claude/.claude-kit-manifest.json`, so `settings.local.json`, knowledge notes
  and anything else added by hand survive it. Generated files edited locally do **not**
  — that is what `/claude-kit:update-setup` is for.
- Never modify application code from this command.
- **Never run `scaffold.mjs` here.** Scaffolding creates and overwrites application code,
  which is `new-project`'s job and only ever correct in an empty directory. This command
  adds a payload to a repo that already has code; running the scaffold would clobber it.
- Never hand-edit generated files to paper over a detection mismatch — fix the answer
  and regenerate.
