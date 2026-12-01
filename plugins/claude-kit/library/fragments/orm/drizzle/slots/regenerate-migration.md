---
name: regenerate-migration
description: Rebuild a branch's Drizzle migration on top of the latest <% project.base_branch %>, when someone else's migration landed there first. Removes the branch's migration files from git without touching any database, merges origin/<% project.base_branch %> in a dedicated worktree, then regenerates one migration with drizzle-kit and proves the snapshot chain and journal order are sound. Use when the user says "/regenerate-migration", "someone else added a migration", "my migration is behind <% project.base_branch %>", "rebase my migration", "regenerate the migration", or hits a conflict in drizzle/meta/_journal.json or a meta/NNNN_snapshot.json.
argument-hint: "[branch] [migration_name] — defaults to the current branch; the name defaults to the removed migration's"
---

# /regenerate-migration — Rebase a Drizzle migration onto the latest `<% project.base_branch %>`

```
/regenerate-migration [branch] [migration_name]
```

## The problem this solves

drizzle-kit numbers migrations by **index**: `0000_init.sql`, `0001_add_orders.sql`, each with a
`meta/NNNN_snapshot.json` that points at the previous one (`prevId`), and one
`meta/_journal.json` listing them in order with the time each was generated (`when`). If a teammate
merges **their** migration into `<% project.base_branch %>` after you generated yours:

- you both wrote `0001` — merging is an add/add conflict on `meta/0001_snapshot.json` and a content
  conflict on `meta/_journal.json`, and no hand-resolution of either is correct;
- worse, if it is resolved anyway, your migration carries the **older** `when`. drizzle-orm's
  migrator applies a migration only when its `when` is later than the newest migration the
  database has already recorded — so on any database that already ran theirs, **yours is silently
  skipped**. No error; the table is just never created.

The fix is always the same: drop your migration files, merge the latest
`<% project.base_branch %>`, regenerate **one** migration on top of the merged schema — then
**prove** the chain is sound before committing it.

## Non-negotiables

| Rule | Why |
|---|---|
| No database is **ever** touched | Not needed: `drizzle-kit generate` and `check` diff the TypeScript schema against the snapshots on disk. They run with `DATABASE_URL` unset |
| Runs in a **dedicated worktree** | The main checkout may carry uncommitted work that exists nowhere else |
| **One** approval gate, then it runs to the merge | Everything before the gate is read-only |
| **Never pushes** | Pushing and the PR belong to `/pr` |
| **Never `drizzle-kit drop`** | It is an interactive picker — it blocks an unattended run — and git restores the same state exactly |

Defers to `.claude/skills/shared/safety-invariants.md` and `backend-migrations`.

## Paths

```bash
MAIN=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")
MIG=<% orm.migrations_dir %>
JOURNAL=$MIG/meta/_journal.json
```

`MAIN` matters from Step 2 on: every `.claude/` script is addressed as `"$MAIN"/.claude/…`,
so the run never depends on what a linked worktree happens to contain.

---

## Step 1 — Detect (read-only, main checkout)

```bash
BRANCH=${1:-$(git rev-parse --abbrev-ref HEAD)}
git fetch origin <% project.base_branch %>
BASE=$(git merge-base "$BRANCH" origin/<% project.base_branch %>)

# OURS — migrations the branch added (each is a .sql plus its meta/NNNN_snapshot.json)
git diff --name-only --diff-filter=A "$BASE" "$BRANCH" -- "$MIG"

# THEIRS — migrations <% project.base_branch %> gained since the merge base
git diff --name-only --diff-filter=A "$BASE" origin/<% project.base_branch %> -- "$MIG"
```

OURS and THEIRS often list the **same** path (`meta/0001_snapshot.json`) — that is the index
collision itself, not a mistake in the diff.

Stop, with a plain explanation, on any of these:

- **`$BRANCH` is `<% project.base_branch %>`** — there is no branch migration to rebase.
- **OURS is empty** — nothing to regenerate.
- **THEIRS is empty** — the branch is already on top of `<% project.base_branch %>`. Say so and
  stop; do **not** regenerate anyway. Re-cutting a correct migration rewrites a reviewed diff for
  nothing.
- **Uncommitted changes under `$MIG`** (`git status --porcelain -- "$MIG"`) — a worktree cannot
  see uncommitted files, so they would be silently dropped. Ask the user to commit them first.
- **OURS contains a `--custom` migration** (a `.sql` you wrote by hand for data, not generated from
  the schema) — regenerating would lose it. Stop and say so; it has to be re-created by hand on
  top of the merge, which is a decision for the user.

**Resolve the migration name now, before the gate**, so the run never stops to ask mid-flight:

- exactly one migration in OURS → reuse its name without the index (`0001_add_orders.sql` → `add_orders`),
- `$2` given → use it,
- otherwise → derive a lower_snake_case name from the branch slug and state it in the gate
  message so the user can override it in their reply.

## Step 2 — Pick the worktree mode

```bash
mkdir -p <% project.worktree_root %>
git worktree prune                       # a crashed earlier run leaves registrations behind
WT=<% project.worktree_root %>/migration-$(basename "$BRANCH")
```

A branch can be checked out in only one worktree at a time, and the user is usually **on** the
branch — so both modes are normal. Detect with `git worktree list`.

| `$BRANCH` is… | Command | What the user does afterwards |
|---|---|---|
| checked out **nowhere** | `git worktree add "$WT" "$BRANCH"` | nothing — commits land on the branch itself |
| checked out (main checkout or another worktree) | `git worktree add -b "$BRANCH-regen" "$WT" "$BRANCH"` | fast-forwards from their own checkout: `git merge --ff-only "$BRANCH-regen"` |

A fresh worktree has no `node_modules`, and drizzle-kit itself lives there. Link every one the
main checkout actually has — with npm workspaces that is the **root** one, where packages are
hoisted:

```bash
for d in .<% each node_app_dirs %> <% . %><% end %>; do
  [ -d "$MAIN/$d/node_modules" ] && ln -sfn "$MAIN/$d/node_modules" "$WT/$d/node_modules"
done
```

## Step 3 — The single approval gate

End the turn with a plain-text report. **Do not** pair it with `AskUserQuestion` — wait for an
explicit "yes" in the user's next message.

Report:
- each migration in OURS and in THEIRS with its journal `when`, so the collision and the ordering
  problem are visible:
  `git show "$BRANCH:$JOURNAL" | jq -r '.entries[] | "\(.tag)  \(.when)"'` and the same for
  `origin/<% project.base_branch %>`,
- the worktree mode and path, and — in `-regen` mode — that the commits land on `$BRANCH-regen`,
- the migration name that will be generated.

Then state exactly what the "yes" authorises:

> Remove the branch migrations → commit → `git fetch origin <% project.base_branch %>` →
> `git merge origin/<% project.base_branch %>` → regenerate one migration → commit it.
> **Nothing is pushed. No database is touched.**

## Step 4 — Remove the branch migrations, from git

```bash
cd "$WT"
git rm -q <each OURS file: the .sql and its meta/NNNN_snapshot.json>
if git cat-file -e "$BASE:$JOURNAL" 2>/dev/null; then
  git show "$BASE:$JOURNAL" > "$JOURNAL" && git add "$JOURNAL"
else
  git rm -q "$JOURNAL"                   # the merge base had no migrations at all
fi
git commit -m "Drop branch migrations ahead of the <% project.base_branch %> merge"
```

Restoring the merge-base journal is **exact**, not an approximation: drizzle-kit appends to the
journal only when it generates a migration, so the merge-base version *is* the branch minus its
own migrations. The commit is required — `git merge` refuses to run over a dirty journal that
`<% project.base_branch %>` also changed. Use `git show … > …`, never the Edit tool: writing a
verbatim git blob back is a restore, and Edit under `meta/` is blocked by
`hooks/protect-generated-files.sh` anyway.

## Step 5 — Merge `<% project.base_branch %>`

```bash
git merge --no-edit origin/<% project.base_branch %>
```

Merge `origin/<% project.base_branch %>`, **not** a local `<% project.base_branch %>`: the local
branch may be stale or checked out elsewhere, and `git checkout <% project.base_branch %>` is
hook-blocked.

After Step 4 the journal equals the merge base, so git takes `<% project.base_branch %>`'s journal
cleanly and their `.sql` and snapshot arrive as plain additions. A conflict under `$MIG` should not
happen. If one does, take their side wholesale — the branch's schema changes come back in Step 6:

```bash
git show MERGE_HEAD:"<conflicted path>" > "<conflicted path>" && git add "<conflicted path>"
```

`git checkout --theirs` is the obvious command and is **hook-blocked**; use the form above.

Expect a conflict in the schema barrel (`<% orm.schema_dir %>/index.ts`) whenever both sides added
a table: resolve it — and any other schema file — with the Edit tool, keeping **both** sides'
exports, following `backend-entities`. Never take one side wholesale for hand-written files.

If a conflict needs a judgement call you cannot make, **stop**: report the conflicted paths and
offer `git merge --abort` (safe here — the worktree holds no uncommitted work).

## Step 6 — Regenerate one migration

```bash
cd "$WT/<% orm.migration_cwd %>"
<% orm.migration_cmd %>
cd "$WT" && git add "$MIG"            # staged, not committed — Step 7 restores from the index
```

Substitute the name resolved in Step 1 for the placeholder. It writes the next index after
`<% project.base_branch %>`'s last migration (theirs was `0001` → yours is now `0002`), a snapshot
whose `prevId` is theirs, and a journal entry with a fresh `when`. One migration, however many were
removed.

## Step 7 — Prove the chain is sound

This is the point of the skill. All checks are offline; report each result. A failure is a
**stop**, not a warning.

1. **Snapshot chain** — every snapshot's `prevId` points at the one before it, with no collision:

   ```bash
   cd "$WT/<% orm.migration_cwd %>"
   npx drizzle-kit check
   ```

   Must print `Everything's fine 🐶🔥`.

2. **No pending schema changes** — the core assertion that the newest snapshot matches the merged
   schema:

   ```bash
   npx drizzle-kit generate --name pending_check
   ```

   Must print `No schema changes, nothing to migrate 😴` and write nothing. If it writes a
   `pending_check` migration instead, the merged schema has changes no migration covers — usually a
   model change someone merged to `<% project.base_branch %>` without its migration. Remove what it
   wrote, restoring the journal from the **index** (Step 6 staged yours; `HEAD` would drop it too):

   ```bash
   cd "$WT"
   git ls-files --others --exclude-standard -- "$MIG" | xargs rm --   # the pending_check files
   git show :"$JOURNAL" > "$JOURNAL"
   ```

   Then stop and report it: it is either carried in your migration (and named in the commit and the PR body) or
   fixed in its own PR onto `<% project.base_branch %>` first.

3. **Journal order** — `when` strictly increases and your entry is last:

   ```bash
   cd "$WT"
   jq -r '.entries[] | "\(.idx)  \(.when)  \(.tag)"' "$JOURNAL"
   git show origin/<% project.base_branch %>:"$JOURNAL" | jq '.entries[-1].when'
   ```

   Your `when` must be greater than the second command's output. This is the check that matters on
   a database: the migrator skips any migration whose `when` is not later than the last one it
   applied.

4. **Migration body** — read the new `.sql`. It must touch only the branch's own tables, columns
   and indexes, and must never re-create or re-drop anything `<% project.base_branch %>`'s migration
   already handled. A duplicate `CREATE TABLE` here is precisely what breaks the chain.

Then the project's gate, run from the main checkout against the worktree:

```bash
"$MAIN"/.claude/scripts/verify.sh quick auto "$WT"
```

Commit the regenerated migration **only** on `VERDICT: PASS`:

```bash
cd "$WT"
git add "$MIG" && git commit -m "Regenerate <name> on top of <% project.base_branch %>"
```

## Step 8 — Report

Print:
- the migrations removed, and the ones on `<% project.base_branch %>` that forced it,
- the merge result and any conflicts resolved,
- the new migration filename,
- every Step 7 result plus the verify verdict,
- in `-regen` mode only, the exact command for the main checkout:
  `git merge --ff-only "$BRANCH-regen"`.

Leave the worktree in place and print the cleanup rather than running it — the run stays
inspectable:

```bash
git -C "$WT" status --porcelain          # must list nothing but the node_modules links
git worktree remove --force "$WT"        # --force only because those links are untracked
git branch -d "$BRANCH-regen"            # -regen mode only
```

Plain `git worktree remove` refuses a worktree holding the untracked `node_modules` links, so
`--force` is needed — and safe only once the status line shows nothing else. The order is required
too: git refuses to delete a branch a worktree still has checked out. Never push; `/pr` owns that.

## Rules

- **Never** `drizzle-kit drop` in this skill — it is interactive, and git restores the same state.
- **Never** `drizzle-kit push` or `migrate` — this skill touches no database.
- **Never** `git checkout` / `switch` / `restore` / `stash` / `clean` / `reset --hard` —
  `hooks/protect-plan-artifacts.sh` blocks them. Use `git show <ref>:<path> > <path>`.
- **Never** hand-edit a `.sql`, a snapshot or the journal. Restoring a git blob verbatim is not an
  edit; typing into one is.
- **Never** run in the main checkout, and **never** push.
- If THEIRS is empty, stop — do not regenerate a migration that is already correct.
