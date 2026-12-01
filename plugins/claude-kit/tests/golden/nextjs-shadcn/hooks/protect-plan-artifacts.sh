#!/bin/bash
# Blocks any attempt to stage or commit workflow artifacts, run destructive git,
# or push in a way the workflow forbids.
#
# docs/plans/ holds plans, fix plans, stop records, run reports and
# *.state.json; docs/qa/ holds QA reports and evidence. They are
# working artifacts, never part of a feature commit. In the repo this was ported
# from that rule lived only as an advisory line in a skill, and plan files were
# repeatedly swept into feature PRs by a `git add -A`.
#
# Also blocks destructive git: a working tree mid-run carries uncommitted work
# that exists nowhere else, so an unattended checkout/restore/stash/clean loses
# it permanently.
#
# These are Loop Safety Invariants 1, 2 and 5 — see
# .claude/skills/shared/safety-invariants.md, which is the canonical list. This
# hook is the only mechanical enforcement any of them have.
#
# Run the fixture after ANY edit to the patterns below:
#   .claude/hooks/test-protect-plan-artifacts.sh
INPUT=$(cat)
CMD=$(echo "$INPUT" | jq -r '.tool_input.command // empty')

[[ -z "$CMD" ]] && exit 0

# =====================================================
# NORMALISE
# =====================================================
# Every pattern below matches `git` immediately followed by its subcommand. Git
# accepts global options in between, and `git -C <path> <subcommand>` is the
# normal way to drive a worktree — pr-review-pipeline.md teaches exactly that
# form. Before this normalisation, `git -C /wt checkout development` and
# `git -C /wt add docs/plans/x.md` both sailed through every guard here, which
# left Loop Safety Invariants 1 and 2 unenforced on the paths that run
# unattended.
#
# Collapse `git <global-opt> [value]` down to a bare `git` until nothing changes,
# so the subcommand ends up adjacent regardless of how many options precede it.
normalize_git() {
  local s="$1" prev=""
  while [[ "$s" != "$prev" ]]; do
    prev="$s"
    # global options that consume a value, as `--opt value` or `--opt=value`
    s=$(printf '%s' "$s" | sed -E \
      's/(^|[^[:alnum:]_.-])git[[:space:]]+(-C|-c|--git-dir|--work-tree|--namespace|--exec-path|--super-prefix)([[:space:]]+|=)[^[:space:]]+/\1git/g')
    # boolean global options
    s=$(printf '%s' "$s" | sed -E \
      's/(^|[^[:alnum:]_.-])git[[:space:]]+(-P|--no-pager|--paginate|--bare|--literal-pathspecs|--icase-pathspecs|--no-replace-objects|--no-optional-locks)([[:space:]])/\1git\3/g')
  done
  printf '%s' "$s"
}

NORM=$(normalize_git "$CMD")

# =====================================================
# SPLIT INTO STATEMENTS
# =====================================================
# Every guard below asks "does THIS command do X to Y", and asking it of the
# whole blob conflates unrelated statements: a script that runs `git add file.ts`
# on one line and merely mentions docs/plans on another was blocked, because both
# strings appeared somewhere in the same tool call. Splitting on shell statement
# separators keeps each check scoped to one command.
#
# Newlines are separators too — a heredoc body would be split as well, but a
# heredoc that contains a destructive git command is not something to wave
# through on a technicality.
STATEMENTS=$(printf '%s' "$NORM" | tr '\n;&|' '\n\n\n\n')

# =====================================================
# WORKFLOW ARTIFACTS
# =====================================================
# Strip `:(exclude)…` pathspec segments first: mentioning the artifact dirs in
# order to EXCLUDE them is the correct usage, and blocking that would block the
# very fix that keeps artifacts out of commits.
ARTIFACT_RE='docs/plans|docs/qa'

while IFS= read -r S; do
  [[ -z "${S// }" ]] && continue
  CHECK=$(printf '%s' "$S" | sed -e "s/'*:(exclude)[^' ]*'*//g")
  if [[ "$CHECK" =~ git[[:space:]]+(add|stage|commit) ]] && [[ "$CHECK" =~ $ARTIFACT_RE ]]; then
    echo "BLOCKED: docs/plans/ and docs/qa/ are working artifacts — never stage or commit them." >&2
    echo "         They stay visible in git status on purpose; keep them out of the index." >&2
    echo "         Offending statement: $S" >&2
    exit 2
  fi
done <<< "$STATEMENTS"

# =====================================================
# BLANKET STAGING
# =====================================================
# The artifact dirs are deliberately NOT git-ignored, so that they stay visible
# in `git status` and keeping them out of the index is an active decision rather
# than something git does silently. The direct consequence is that `git add -A`
# stages them, which is exactly how plan files reached feature PRs in the repo
# this was ported from.
#
# The guard above only fires when a command NAMES an artifact path. A blanket
# stage names nothing and sweeps everything, so it needs its own rule.
RE_BLANKET='git[[:space:]]+(add|stage)[[:space:]]+[^;]*(-A|--all|\.)([[:space:]]|$)'
RE_COMMIT_ALL='git[[:space:]]+commit[^;]*[[:space:]](-a|-am|-ma|--all)([[:space:]]|$)'

while IFS= read -r S; do
  [[ -z "${S// }" ]] && continue
  # An explicit exclude pathspec is the correct way to do this, and is allowed.
  [[ "$S" == *'(exclude)'* ]] && continue
  if [[ "$S" =~ $RE_BLANKET ]] || [[ "$S" =~ $RE_COMMIT_ALL ]]; then
    echo "BLOCKED: a blanket stage sweeps in docs/plans/ and docs/qa/," >&2
    echo "         which are working artifacts and are deliberately not git-ignored." >&2
    echo "         Stage the files you meant by name, or exclude the artifacts:" >&2
    echo "           git add -A -- ':/' ':(exclude)docs/plans' ':(exclude)docs/qa'" >&2
    echo "         Offending statement: $S" >&2
    exit 2
  fi
done <<< "$STATEMENTS"

# =====================================================
# DESTRUCTIVE GIT ON A TREE WITH WIP
# =====================================================
# Branch creation is fine and is used by the normal flow, so `git checkout -b`
# and `git switch -c` are explicitly allowed; only the forms that discard
# working-tree changes are blocked.
while IFS= read -r S; do
  [[ -z "${S// }" ]] && continue
  DESTRUCTIVE=""
  if   [[ "$S" =~ git[[:space:]]+checkout ]] && [[ ! "$S" =~ git[[:space:]]+checkout[[:space:]]+-b ]]; then
    DESTRUCTIVE="git checkout (without -b)"
  elif [[ "$S" =~ git[[:space:]]+switch ]] && [[ ! "$S" =~ git[[:space:]]+switch[[:space:]]+-c ]]; then
    DESTRUCTIVE="git switch (without -c)"
  elif [[ "$S" =~ git[[:space:]]+(restore|stash|clean)([[:space:]]|$) ]]; then
    DESTRUCTIVE="git restore/stash/clean"
  elif [[ "$S" =~ git[[:space:]]+reset[[:space:]]+--hard ]]; then
    DESTRUCTIVE="git reset --hard"
  fi
  if [[ -n "$DESTRUCTIVE" ]]; then
    echo "BLOCKED: $DESTRUCTIVE discards working-tree changes, and a run in progress carries" >&2
    echo "         uncommitted work that exists nowhere else. To undo an edit, revert it" >&2
    echo "         with the Edit tool instead." >&2
    echo "         Allowed: git checkout -b / git switch -c (branch creation)." >&2
    echo "         Offending statement: $S" >&2
    exit 2
  fi
done <<< "$STATEMENTS"

# =====================================================
# FORBIDDEN PUSHES
# =====================================================
# "Never force-push, never push to the base branch" is a Loop Safety Invariant
# that otherwise lives only in prose. An unattended run is exactly where a
# rewritten remote branch is unrecoverable.
#
# The patterns live in variables on purpose: inside `[[ =~ ]]` bash parses an
# unquoted `|` or `;` as shell syntax before the regex engine ever sees it, and
# the resulting error exits 2 — which a PreToolUse hook reads as "blocked". A
# broken guard that blocks everything looks identical to a working one until it
# blocks something you needed. The fixture catches exactly this.
RE_PUSH='git[[:space:]]+push'
RE_FORCE='(--force|--force-with-lease|--force-if-includes|[[:space:]]-f([[:space:]]|$))'
RE_BASE='git[[:space:]]+push[[:space:]][^;]*(origin[[:space:]]+main([[:space:]]|$)|HEAD:(refs/heads/)?main([[:space:]]|$))'

while IFS= read -r S; do
  [[ -z "${S// }" ]] && continue
  [[ "$S" =~ $RE_PUSH ]] || continue
  if [[ "$S" =~ $RE_FORCE ]]; then
    echo "BLOCKED: force-push. A branch under review may have commits you did not fetch," >&2
    echo "         and an unattended rewrite of a remote branch is unrecoverable." >&2
    echo "         Offending statement: $S" >&2
    exit 2
  fi
  if [[ "$S" =~ $RE_BASE ]]; then
    echo "BLOCKED: direct push to main. Changes reach a base branch through a PR." >&2
    echo "         Offending statement: $S" >&2
    exit 2
  fi
done <<< "$STATEMENTS"

# =====================================================
# TEXT THAT NAMES THE SETUP (project.private_setup)
# =====================================================
# This repository is read by people the setup is not for. Commit messages, PR
# titles and bodies and review comments are checked against
# scripts/setup-leak-check.sh, whose name list is generated from what was
# emitted. Invocations of our own scripts (`.claude/scripts/pr.sh …`) are
# stripped first: running pr.sh is fine, its arguments are what must be clean.
# A push is checked too — every commit it would publish.
LEAK="$(cd "$(dirname "${BASH_SOURCE[0]}")/../scripts" && pwd)/setup-leak-check.sh"
LDIR=$(echo "$INPUT" | jq -r '.cwd // empty')
[[ -z "$LDIR" ]] && LDIR="$PWD"

RE_TEXT_GIT='git[[:space:]]+commit'
RE_TEXT_PRSH='(^|[[:space:]/])pr\.sh([[:space:]]|$)'
RE_TEXT_GH='gh[[:space:]]+(pr[[:space:]]+(create|edit|comment|review)|issue[[:space:]]+comment)'
RE_TEXT_API='gh[[:space:]]+api[[:space:]].*(comments|reviews)'
RE_FILE_ARG='(^|[[:space:]])(-F|--file|--body-file)[[:space:]=]+([^[:space:]]+)'
RE_SELF='(^|[;&|(])[[:space:]]*(bash[[:space:]]+)?[^[:space:];&|]*\.claude/(scripts|hooks)/[a-z-]+\.sh'
RE_LCD='^[[:space:]]*cd[[:space:]]+([^[:space:]]+)'
RE_LDASH_C='git[[:space:]]+-C[[:space:]]+([^[:space:]]+)'

lunquote() {
  local d="$1"
  d="${d#\"}"; d="${d%\"}"; d="${d#\'}"; d="${d%\'}"
  d="${d/#\~/$HOME}"
  [[ "$d" == /* || "$d" == "-" ]] || d="$LDIR/$d"
  printf '%s' "$d"
}

leak_block() {
  echo "BLOCKED: this text names the AI setup, and this repository is read by people it is not for." >&2
  echo "         AI co-author lines are fine; skill, command, agent and script names," >&2
  echo "         .claude/ paths and docs/plans|docs/qa are not. Say what changed and why instead:" >&2
  printf '%s\n' "$1" | sed 's/^/           /' >&2
  exit 2
}

if [[ -x "$LEAK" ]]; then
  CHECK_TEXT=0
  PUSH_DIR=""
  while IFS= read -r S; do
    [[ -z "${S// }" ]] && continue
    if [[ "$S" =~ $RE_LCD ]]; then LDIR=$(lunquote "${BASH_REMATCH[1]}"); continue; fi
    N=$(normalize_git "$S")
    if [[ "$N" =~ $RE_TEXT_GIT || "$S" =~ $RE_TEXT_PRSH || "$S" =~ $RE_TEXT_GH || "$S" =~ $RE_TEXT_API ]]; then
      CHECK_TEXT=1
    fi
    if [[ "$N" =~ git[[:space:]]+push ]]; then
      PUSH_DIR="$LDIR"
      [[ "$S" =~ $RE_LDASH_C ]] && PUSH_DIR=$(lunquote "${BASH_REMATCH[1]}")
    fi
    # A body passed as a file is text too.
    if [[ "$S" =~ $RE_TEXT_GH || "$S" =~ $RE_TEXT_API || "$N" =~ $RE_TEXT_GIT ]] && [[ "$S" =~ $RE_FILE_ARG ]]; then
      F=$(lunquote "${BASH_REMATCH[3]}")
      if [[ "$F" != "-" && -f "$F" ]]; then
        HITS=$("$LEAK" "$F") || leak_block "$HITS"
      fi
    fi
  done <<< "$(printf '%s' "$CMD" | tr ';&|' '\n\n\n')"

  if [[ $CHECK_TEXT -eq 1 ]]; then
    STRIPPED=$(printf '%s\n' "$CMD" | sed -E "s#$RE_SELF#\1#g")
    HITS=$(printf '%s\n' "$STRIPPED" | "$LEAK") || leak_block "$HITS"
  fi

  if [[ -n "$PUSH_DIR" ]]; then
    HITS=$(git -C "$PUSH_DIR" log HEAD --not --remotes --format='%h %B' 2>/dev/null | "$LEAK") || leak_block "$HITS
(in a commit not yet pushed: reword it with git commit --amend before pushing)"
  fi
fi

# =====================================================
# PUSH WITHOUT A VERIFY PASS
# =====================================================
# Invariant 3, "never commit or push on a non-PASS verdict", is otherwise prose.
# verify.sh records every tree it passes (scripts/verify-stamp.sh); a push of a
# HEAD whose tree is not on that list is blocked. Commits are not gated here —
# an intermediate local commit is harmless — but nothing leaves the machine
# unverified. pr.sh, which commits and pushes inside one script this hook cannot
# see into, carries the same check itself.
#
# Only pushes of THIS repository are gated: the target directory is followed
# through `cd <dir>` statements and `git -C <dir>`, starting from the hook's
# cwd. A target counts when it shares this repo's git common dir (the main
# checkout and every worktree of it) or carries its own verify-stamp.sh.
# Deleting a remote branch or pushing tags carries no code and is not gated.
HOOK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STAMP="$(cd "$HOOK_DIR/../scripts" 2>/dev/null && pwd)/verify-stamp.sh"
OWN_COMMON=$(git -C "$HOOK_DIR" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)
DIR=$(echo "$INPUT" | jq -r '.cwd // empty')
[[ -z "$DIR" ]] && DIR="$PWD"

unquote() {
  local d="$1"
  d="${d#\"}"; d="${d%\"}"; d="${d#\'}"; d="${d%\'}"
  d="${d/#\~/$HOME}"
  [[ "$d" == /* ]] || d="$DIR/$d"
  printf '%s' "$d"
}

RE_CD='^[[:space:]]*cd[[:space:]]+([^[:space:]]+)'
RE_DASH_C='git[[:space:]]+-C[[:space:]]+([^[:space:]]+)'
RE_NO_CODE='(--delete|[[:space:]]-d([[:space:]]|$)|--tags|[[:space:]]:[^[:space:]]+)'

if [[ -x "$STAMP" ]]; then
  # Raw statements, not $STATEMENTS: normalisation strips the `-C <dir>` that
  # names the push target.
  while IFS= read -r S; do
    [[ -z "${S// }" ]] && continue
    if [[ "$S" =~ $RE_CD ]]; then
      DIR=$(unquote "${BASH_REMATCH[1]}")
      continue
    fi
    N=$(normalize_git "$S")
    [[ "$N" =~ $RE_PUSH ]] || continue
    [[ "$N" =~ $RE_NO_CODE ]] && continue
    TARGET="$DIR"
    [[ "$S" =~ $RE_DASH_C ]] && TARGET=$(unquote "${BASH_REMATCH[1]}")
    TOP=$(git -C "$TARGET" rev-parse --show-toplevel 2>/dev/null) || continue
    COMMON=$(git -C "$TOP" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)
    [[ -n "$OWN_COMMON" && "$COMMON" == "$OWN_COMMON" ]] || [[ -x "$TOP/.claude/scripts/verify-stamp.sh" ]] || continue
    TREE=$("$STAMP" head "$TOP" 2>/dev/null) || continue
    if ! "$STAMP" check "$TOP" "$TREE"; then
      echo "BLOCKED: push without a verify PASS. HEAD's code ($TREE) was never passed by verify.sh" >&2
      echo "         (safety invariant 3). Run .claude/scripts/verify.sh full on this exact code, then push." >&2
      echo "         Offending statement: $S" >&2
      exit 2
    fi
  done <<< "$(printf '%s' "$CMD" | tr '\n;&|' '\n\n\n\n')"
fi

exit 0
