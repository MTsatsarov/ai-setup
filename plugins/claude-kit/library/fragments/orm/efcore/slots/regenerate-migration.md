---
name: regenerate-migration
description: Rebuild a branch's EF Core migration on top of the latest <% project.base_branch %>, when someone else's migration landed there first. Removes the branch's migrations from git without touching any database, merges origin/<% project.base_branch %> in a dedicated worktree, then regenerates one migration and proves the model snapshot is sound. Use when the user says "/regenerate-migration", "someone else added a migration", "my migration is behind <% project.base_branch %>", "rebase my migration", "regenerate the migration", or hits a conflict in <% orm.context_class %>ModelSnapshot.cs.
argument-hint: "[branch] [MigrationName] — defaults to the current branch; the name defaults to the removed migration's"
---

# /regenerate-migration — Rebase an EF Core migration onto the latest `<% project.base_branch %>`

```
/regenerate-migration [branch] [MigrationName]
```

## The problem this solves

EF Core migrations are timestamp-ordered and share one generated snapshot,
`<% orm.context_class %>ModelSnapshot.cs`. Your migration encodes "the model as it was when I
ran `migrations add`". If a teammate merges **their** migration into `<% project.base_branch %>`
afterwards, yours is built on a model that no longer exists:

- it sorts **before** theirs by timestamp, so it would replay in the wrong order,
- its `.Designer.cs` embeds the model from before their migration,
- merging your branch resolves the snapshot to something that matches neither side.

Nothing here fails at build time. It fails later, as a migration chain that cannot be applied
from scratch. The fix is always the same: drop your migrations, merge the latest
`<% project.base_branch %>`, regenerate **one** migration on top of the merged model — then
**prove** the result is sound before committing it.

## Non-negotiables

| Rule | Why |
|---|---|
| No database is **ever** touched | Not needed: `migrations add` and `has-pending-model-changes` are pure model diffs. Correctness on `<% project.base_branch %>` is the goal, not your local schema — so no `Down()` ever runs against your data |
| Runs in a **dedicated worktree** | The main checkout may carry uncommitted work that exists nowhere else |
| **One** approval gate, then it runs to the merge | Everything before the gate is read-only |
| **Never pushes** | Pushing and the PR belong to `/pr` |

Defers to `.claude/skills/shared/safety-invariants.md` and `backend-migrations`.

## Paths

```bash
MAIN=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")
MIG=<% orm.migrations_dir %>
SNAP=$MIG/<% orm.context_class %>ModelSnapshot.cs
```

`MAIN` matters from Step 2 on: every `.claude/` script is addressed as `"$MAIN"/.claude/…`,
so the run never depends on what a linked worktree happens to contain.

---

## Step 1 — Detect (read-only, main checkout)

```bash
BRANCH=${1:-$(git rev-parse --abbrev-ref HEAD)}
git fetch origin <% project.base_branch %>
BASE=$(git merge-base "$BRANCH" origin/<% project.base_branch %>)

# OURS — migrations the branch added (each is a .cs plus its .Designer.cs)
git diff --name-only --diff-filter=A "$BASE" "$BRANCH" -- "$MIG"

# THEIRS — migrations <% project.base_branch %> gained since the merge base
git diff --name-only --diff-filter=A "$BASE" origin/<% project.base_branch %> -- "$MIG"
```

Stop, with a plain explanation, on any of these:

- **`$BRANCH` is `<% project.base_branch %>`** — there is no branch migration to rebase.
- **OURS is empty** — nothing to regenerate.
- **THEIRS is empty** — the branch is already on top of `<% project.base_branch %>`. Say so and
  stop; do **not** regenerate anyway. Re-cutting a correct migration rewrites a reviewed diff for
  nothing.
- **Uncommitted changes under `$MIG`** (`git status --porcelain -- "$MIG"`) — a worktree cannot
  see uncommitted files, so they would be silently dropped. Ask the user to commit them first.

**Resolve the migration name now, before the gate**, so the run never stops to ask mid-flight:

- exactly one migration in OURS → reuse its name verbatim (`20261201144556_AddOrder.cs` → `AddOrder`),
- `$2` given → use it,
- otherwise → derive a PascalCase name from the branch slug and state it in the gate message so
  the user can override it in their reply.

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
<% if has_node_apps %>
A fresh worktree has no `node_modules`. Link every one the main checkout actually has, so
`verify.sh`'s Node legs mean something:

```bash
for d in .<% each node_app_dirs %> <% . %><% end %>; do
  [ -d "$MAIN/$d/node_modules" ] && ln -sfn "$MAIN/$d/node_modules" "$WT/$d/node_modules"
done
```
<% end %>
## Step 3 — The single approval gate

End the turn with a plain-text report. **Do not** pair it with `AskUserQuestion` — wait for an
explicit "yes" in the user's next message.

Report:
- each migration in OURS and in THEIRS, with its timestamp, so the ordering problem is visible,
- the worktree mode and path, and — in `-regen` mode — that the commits land on `$BRANCH-regen`,
- the migration name that will be generated.

Then state exactly what the "yes" authorises:

> Remove the branch migrations → commit → `git fetch origin <% project.base_branch %>` →
> `git merge origin/<% project.base_branch %>` → regenerate one migration → commit it.
> **Nothing is pushed. No database is touched.**

## Step 4 — Remove the branch migrations, from git

**Never use `dotnet ef migrations remove` here.** Without `--force` it refuses when the migration
is applied to your local database; with `--force` it runs your `Down()` against it. Both are
wrong for this skill. Restore from git instead:

```bash
cd "$WT"
git rm -q <each OURS file: the .cs and its .Designer.cs>
if git cat-file -e "$BASE:$SNAP" 2>/dev/null; then
  git show "$BASE:$SNAP" > "$SNAP" && git add "$SNAP"
else
  git rm -q "$SNAP"                      # the merge base had no migrations at all
fi
git commit -m "Drop branch migrations ahead of the <% project.base_branch %> merge"
```

Restoring the merge-base snapshot is **exact**, not an approximation: the snapshot changes only
when a migration is added or removed, so the merge-base version *is* the branch minus its own
migrations.

Two things that look optional and are not:

- **The commit.** `git merge` refuses to run while the snapshot is dirty, because
  `<% project.base_branch %>` also changed it.
- **`git show … > …` rather than the Edit tool.** Writing a verbatim git blob back is a restore,
  not a hand-edit of a generated file — and Edit on the snapshot is blocked by
  `hooks/protect-generated-files.sh` anyway.

## Step 5 — Merge `<% project.base_branch %>`

```bash
git merge --no-edit origin/<% project.base_branch %>
```

Merge `origin/<% project.base_branch %>`, **not** a local `<% project.base_branch %>`: the local
branch may be stale or checked out elsewhere, and `git checkout <% project.base_branch %>` is
hook-blocked. A freshly fetched `origin/<% project.base_branch %>` *is* the latest.

After Step 4 the branch's snapshot equals the merge base, so git takes
`<% project.base_branch %>`'s snapshot cleanly and their migrations arrive as plain additions. A
snapshot conflict should not happen. If one does:

```bash
git show MERGE_HEAD:"$SNAP" > "$SNAP" && git add "$SNAP"
```

Take `<% project.base_branch %>`'s side wholesale — the branch's model changes come back in
Step 6 regardless. `git checkout --theirs` is the obvious command and is **hook-blocked**; use
the form above.

Conflicts in non-generated files — entities, `Data/Configurations/`, the `<% orm.context_class %>`
partials, permission constants — are resolved with the Edit tool, following the governing skill
(`backend-entities`, and `backend-permissions` where it exists). Never take one side wholesale
for those.

If a conflict needs a judgement call you cannot make, **stop**: report the conflicted paths and
offer `git merge --abort` (safe here — the worktree holds no uncommitted work).

## Step 6 — Regenerate one migration

```bash
cd "$WT"
dotnet tool restore        # the repo-local dotnet-ef, pinned to EF Core <% orm.efcore_version %>
dotnet build               # restores obj/ — without it `dotnet ef` fails at once with NETSDK1004
cd "$WT/<% orm.migration_cwd %>"
<% orm.migration_cmd %>
```

Substitute the name resolved in Step 1 for the placeholder. `migrations add` is a pure model diff
— it does not connect to a database, and an unset connection string is fine. One migration,
however many were removed.

## Step 7 — Prove the snapshot is sound

This is the point of the skill. All checks are offline; report each result. A failure is a
**stop**, not a warning.

1. **No pending model changes** — the core assertion that the snapshot matches the merged model:

   ```bash
   cd "$WT/<% orm.migration_cwd %>"
   dotnet ef migrations has-pending-model-changes
   ```

   Must print `No changes have been made to the model since the last migration.` Never pass
   `--no-build`: the assembly would lack the migration Step 6 just generated and report a false
   "changes pending". If it builds and then hangs without a verdict, the app's startup does real
   work inside `builder.Build()` — stop and report it; the fix is an
   `IDesignTimeDbContextFactory<<% orm.context_class %>>`, which is a change for its own PR.

2. **Ordering** — the new migration sorts after every migration on `<% project.base_branch %>`:

   ```bash
   cd "$WT"
   git ls-tree --name-only origin/<% project.base_branch %> "$MIG/" | xargs -n1 basename \
     | grep -E '^[0-9]{14}_' | grep -v '\.Designer\.cs$' | sort | tail -1   # newest on <% project.base_branch %>
   ls "$MIG" | grep -E '^[0-9]{14}_' | grep -v '\.Designer\.cs$' | sort | tail -1   # newest here
   ```

   Both lines keep timestamped migrations only — unfiltered, the snapshot sorts last and hides
   the answer. The second line must be yours, and newer than the first. A teammate's future-dated migration, or clock skew, breaks this
   — and it is exactly the failure the skill exists to prevent.

3. **Snapshot delta** — `git diff origin/<% project.base_branch %> -- "$SNAP"` must contain only the
   branch's own model changes, and `ProductVersion` must still read `<% orm.efcore_version %>`:

   ```bash
   grep -o 'ProductVersion", "[^"]*"' "$SNAP"
   ```

   A different version or a wholesale reordering means a `dotnet-ef` other than the repo-local one
   generated it (a global install shadowing the manifest) — stop and report, do not commit.

4. **Migration body** — read the new `Up()` and `Down()`. They must touch only the branch's own
   objects, and must never re-create or re-drop anything `<% project.base_branch %>`'s migration
   already handled. A duplicate `CreateTable`/`AddColumn` here is precisely what breaks the chain.

   `migrations add` emits **every** model-vs-snapshot difference, so a re-cut also picks up drift
   already on `<% project.base_branch %>` — a model change someone merged without its migration.
   Do not strip those operations: the regenerated snapshot would then assert schema the database
   lacks, and EF never emits them again. Stop and report them — they are either carried (and named
   in the commit and the PR body) or fixed in their own PR onto `<% project.base_branch %>` first.

Then the project's gate, run from the main checkout against the worktree:

```bash
"$MAIN"/.claude/scripts/verify.sh quick auto "$WT"
```

Commit the regenerated migration **only** on `VERDICT: PASS`:

```bash
cd "$WT"
git add "$MIG" && git commit -m "Regenerate <Name> on top of <% project.base_branch %>"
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
git -C "$WT" status --porcelain          # must list nothing<% if has_node_apps %> but the node_modules links<% end %>
git worktree remove<% if has_node_apps %> --force<% end %> "$WT"
git branch -d "$BRANCH-regen"            # -regen mode only
```
<% if has_node_apps %>
Plain `git worktree remove` refuses a worktree holding the untracked `node_modules` links, so
`--force` is needed — and safe only once the status line shows nothing else.
<% end %>
The order is required: git refuses to delete a branch a worktree still has checked out. Never
push; `/pr` owns that.

## Rules

- **Never** `dotnet ef migrations remove` in this skill — it can revert your local database.
- **Never** `git checkout` / `switch` / `restore` / `stash` / `clean` / `reset --hard` —
  `hooks/protect-plan-artifacts.sh` blocks them. Use `git show <ref>:<path> > <path>`.
- **Never** hand-edit the snapshot or a migration file. Restoring a git blob verbatim is not an
  edit; typing into one is.
- **Never** run in the main checkout, and **never** push.
- If THEIRS is empty, stop — do not regenerate a migration that is already correct.
