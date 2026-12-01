#!/usr/bin/env bash
# =====================================================
# review-plan.sh — runs one review the same way every time
# =====================================================
#
#   review-plan.sh prepare <PR> [--worktree <path>]
#   review-plan.sh prepare --working-tree <path> [--base <commit>]
#   review-plan.sh check   <review-dir>
#   review-plan.sh merge   <review-dir>
#
# The pr-reviewer agent decides what is wrong with the code. Everything around
# that decision is mechanical and lives here, so it cannot vary between runs:
#
#   prepare  PR mode: checks the PR out in a detached worktree (or takes the
#            caller's, uncommitted fixes included). Working-tree mode: reviews
#            the given tree as it stands, against origin/main.
#            Then lists the reviewable files and every diff hunk, runs
#            review-lint.sh, and splits a large change into shards — one
#            pr-reviewer agent each
#   check    proves the agents' outputs cover every hunk and answer every lint
#            row, and writes the gaps for one more agent when they do not
#   merge    joins the outputs and the kept lint rows into one finding list,
#            numbered in file order — the list the calling skill phrases
#
# The review dir sits next to the reviewed tree (<tree>.review), never inside
# it: an untracked file in the tree would be reviewed as part of the change.
#
# A change is split when it has at least SPLIT_FILES reviewable files or
# SPLIT_LINES changed lines. One agent's cost grows faster than the change, so
# splitting a large one is about cost-neutral, while splitting a small one only
# repeats the fixed cost of loading the rules.
#
# Run .claude/scripts/test-review-plan.sh after ANY edit.
# =====================================================
set -uo pipefail

SPLIT_FILES="${REVIEW_SPLIT_FILES:-30}"
SPLIT_LINES="${REVIEW_SPLIT_LINES:-1500}"
SHARD_FILES=20
SHARD_LINES=1000
MAX_SHARDS=4

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LINT="$HERE/review-lint.sh"

die() { echo "review-plan: $*" >&2; exit 1; }

# =====================================================
# prepare
# =====================================================
# area <path> — the shard grouping key: the index of the LAST area whose
# pattern matches (areas overlap — a co-located spec is backend and tests, and
# belongs with the tests), 99 for a file no area owns. 99 files ride in shard 1.
AREA_RE=('^apps/api/' '(^apps/api/test/|\.spec\.ts$|\.e2e-spec\.ts$)' '^apps/web/' )
area() {
  local f="$1" i hit=99 re
  for ((i = 0; i < ${#AREA_RE[@]}; i++)); do
    re="${AREA_RE[$i]}"
    [[ "$f" =~ $re ]] && hit=$i
  done
  echo "$hit"
}

# shard <files.tsv> <dir> — writes shard-<k>.files, prints the shard count
shard() {
  local files="$1" dir="$2" total_files total_lines
  total_files=$(grep -c . "$files")
  total_lines=$(awk -F'\t' '{ s += $2 } END { print s + 0 }' "$files")
  if (( total_files < SPLIT_FILES && total_lines < SPLIT_LINES )); then
    cut -f1 "$files" >"$dir/shard-1.files"
    echo 1
    return
  fi
  while IFS=$'\t' read -r f n; do printf '%s\t%s\t%s\n' "$(area "$f")" "$f" "$n"; done <"$files" \
    | sort -t$'\t' -k1,1n -k2,2 >"$dir/areas.tsv"
  awk -F'\t' -v sf="$SHARD_FILES" -v sl="$SHARD_LINES" -v max="$MAX_SHARDS" -v dir="$dir" '
    function ceil(x) { return x == int(x) ? x : int(x) + 1 }
    { if ($1 == 99) { other[++nother] = $2; next } n++; a[n] = $1; f[n] = $2; l[n] = $3 + 0; tf++; tl += $3 }
    END {
      if (n == 0) { for (i = 1; i <= nother; i++) print other[i] > (dir "/shard-1.files"); print 1; exit }
      want = ceil(tf / sf); if (ceil(tl / sl) > want) want = ceil(tl / sl)
      if (want > max) want = max
      if (want < 2) want = 2
      target = 1 / want
      k = 1; cw = 0
      for (i = 1; i <= n; i++) {
        w = 0.5 / tf + (tl > 0 ? 0.5 * l[i] / tl : 0.5 / tf)
        if (cw > 0 && k < want && (cw + w > target * 1.15 || (a[i] != a[i - 1] && cw >= target * 0.4))) { k++; cw = 0 }
        print f[i] > (dir "/shard-" k ".files"); cw += w
      }
      for (i = 1; i <= nother; i++) print other[i] > (dir "/shard-1.files")
      print k
    }' "$dir/areas.tsv"
}

# deps <main> <worktree> <base> — what LSP needs in a fresh worktree
deps() {
  local main="$1" wt="$2" base="$3" d
  # The setup is private, so .claude/ is not in git and a fresh worktree has none.
  [[ -e "$wt/.claude" ]] || ln -sfn "$main/.claude" "$wt/.claude"
  # '.' first: npm workspaces hoist every app's packages into the ROOT
  # node_modules, and an app dir then has none of its own to link.
  for d in . 'apps/api' 'apps/web' ; do
    [[ -d "$wt/$d" ]] || continue
    [[ "$d" != . || -f "$wt/package.json" ]] || continue
    if git -C "$wt" diff --quiet "$base" -- "$d/package.json" "$d/package-lock.json" 2>/dev/null \
       && [[ -d "$main/$d/node_modules" ]]; then
      ln -sfn "$main/$d/node_modules" "$wt/$d/node_modules"
    else
      (cd "$wt/$d" && npm install --no-audit --no-fund >/dev/null 2>&1) \
        || echo "review-plan: npm install failed in $wt/$d — LSP there may be degraded" >&2
    fi
  done
  if compgen -G "$wt/*.sln" >/dev/null || compgen -G "$wt/*.slnx" >/dev/null; then
    (cd "$wt" && dotnet restore >/dev/null 2>&1) \
      || echo "review-plan: dotnet restore failed in $wt — LSP on C# may be degraded" >&2
  fi
}

prepare() {
  local pr="" wt="" mode="pr" reuse=0 base_at=""
  case "${1:-}" in
    --working-tree)
      mode="tree"; wt="${2:?--working-tree needs a path}"
      [[ "${3:-}" == "--base" ]] && base_at="${4:?--base needs a commit}"
      ;;
    *)
      pr="${1:?usage: review-plan.sh prepare <PR> [--worktree <path>] | --working-tree <path>}"
      [[ "$pr" =~ ^[0-9]+$ ]] || die "PR must be a number, got $pr"
      [[ "${2:-}" == "--worktree" ]] && { wt="${3:?--worktree needs a path}"; reuse=1; }
      ;;
  esac

  local main
  main=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)") \
    && [[ "$main" != "." ]] || die "not inside a git repository"

  local base_ref title head_ref number base
  if [[ "$mode" == "tree" ]]; then
    wt=$(cd "$wt" 2>/dev/null && pwd -P) || die "no such directory: $2"
    git -C "$wt" rev-parse --show-toplevel >/dev/null 2>&1 || die "$wt is not a git checkout"
    number="-"; title="-"; base_ref="main"
    head_ref=$(git -C "$wt" rev-parse --abbrev-ref HEAD)
    if [[ -n "$base_at" ]]; then
      base=$(git -C "$wt" rev-parse --verify "$base_at^{commit}" 2>/dev/null) || die "no such commit: $base_at"
    else
      git -C "$wt" fetch -q origin "$base_ref" 2>/dev/null
      base=$(git -C "$wt" merge-base HEAD "origin/$base_ref" 2>/dev/null \
        || git -C "$wt" merge-base HEAD "$base_ref" 2>/dev/null) \
        || die "no merge-base with origin/$base_ref"
    fi
  else
    local meta
    meta=$(gh pr view "$pr" --json title,baseRefName,headRefName) || die "gh pr view $pr failed"
    base_ref=$(jq -r .baseRefName <<<"$meta"); head_ref=$(jq -r .headRefName <<<"$meta")
    title=$(jq -r .title <<<"$meta"); number="$pr"

    if (( reuse )); then
      wt=$(cd "$wt" 2>/dev/null && pwd -P) || die "no such directory: $wt"
      git -C "$main" worktree list --porcelain | grep -qxF "worktree $wt" || die "$wt is not a worktree of $main"
    else
      local root="~/repos/nextjs-shadcn-worktrees"
      root="${root/#\~/$HOME}"
      wt="$root/pr-$pr"
      git -C "$main" worktree remove --force "$wt" 2>/dev/null   # a crashed run's leftover
      git -C "$main" worktree prune
      git -C "$main" fetch -q origin "pull/$pr/head:refs/pr-review/$pr" --force || die "cannot fetch PR #$pr"
      mkdir -p "$root"
      git -C "$main" worktree add -q --detach "$wt" "refs/pr-review/$pr" || die "cannot create $wt"
      git -C "$main" update-ref -d "refs/pr-review/$pr"
      wt=$(cd "$wt" && pwd -P)
    fi
    git -C "$main" fetch -q origin "$base_ref" 2>/dev/null
    base=$(git -C "$wt" merge-base "origin/$base_ref" HEAD) || die "no merge-base with origin/$base_ref"
  fi

  local dir="${wt%/}.review"
  rm -rf "$dir"; mkdir -p "$dir"
  {
    printf 'pr\t%s\n' "$number"
    printf 'title\t%s\n' "$title"
    printf 'headRefName\t%s\n' "$head_ref"
    printf 'baseRefName\t%s\n' "$base_ref"
    printf 'worktree\t%s\n' "$wt"
    printf 'base\t%s\n' "$base"
  } >"$dir/meta.tsv"

  "$LINT" --files "$wt" "$base" >"$dir/files.tsv"

  while IFS=$'\t' read -r f _; do
    if git -C "$wt" ls-files --error-unmatch -- "$f" >/dev/null 2>&1; then
      git -C "$wt" diff --no-color --no-ext-diff "$base" -- "$f" \
        | awk -v f="$f" '/^@@/ { s = $0; sub(/^@@ -[0-9,]+ \+/, "", s); sub(/[ ,@].*/, "", s); print f "\t+" s }'
    else
      printf '%s\t+1\n' "$f"
    fi
  done <"$dir/files.tsv" >"$dir/hunks.tsv"

  "$LINT" "$wt" "$base" | awk -F'\t' '{ print "L" NR "\t" $0 }' >"$dir/lint.tsv"

  local shards
  shards=$(shard "$dir/files.tsv" "$dir")

  [[ "$mode" == "pr" ]] && (( ! reuse )) && deps "$main" "$wt" "$base"

  printf 'DIR=%s\n' "$dir"
  printf 'WORKTREE=%s\n' "$wt"
  printf 'SHARDS=%s\n' "$shards"
  printf 'FILES=%s\n' "$(grep -c . "$dir/files.tsv")"
  printf 'LINES=%s\n' "$(awk -F'\t' '{ s += $2 } END { print s + 0 }' "$dir/files.tsv")"
  printf 'HUNKS=%s\n' "$(grep -c . "$dir/hunks.tsv")"
  printf 'LINT_CERTAIN=%s\n' "$(awk -F'\t' '$2 == "certain"' "$dir/lint.tsv" | grep -c .)"
  printf 'LINT_CANDIDATE=%s\n' "$(awk -F'\t' '$2 == "candidate"' "$dir/lint.tsv" | grep -c .)"
}

# =====================================================
# check
# =====================================================
outputs() { ls "$1"/out-*.md 2>/dev/null | sort -V; }

check() {
  local dir="${1:?usage: review-plan.sh check <review-dir>}"
  [[ -f "$dir/hunks.tsv" ]] || die "$dir is not a prepared review dir"
  local shards k missing_out=0
  shards=$(ls "$dir"/shard-*.files 2>/dev/null | grep -c .)
  for (( k = 1; k <= shards; k++ )); do
    if [[ ! -s "$dir/out-$k.md" ]]; then
      echo "✖ shard $k wrote no output ($dir/out-$k.md)"
      missing_out=1
    fi
  done

  local outs
  outs=$(outputs "$dir")
  # shellcheck disable=SC2086 — one word per output file
  awk '
    /^## / { sec = $0; next }
    sec == "## Coverage" && /^- / {
      s = substr($0, 3); sub(/[ \t]+(—|-|--)[ \t].*$/, "", s); gsub(/`/, "", s)
      i = match(s, /:\+[0-9]+$/); if (i) print substr(s, 1, i - 1) "\t" substr(s, i + 1)
    }' $outs /dev/null | sort -u >"$dir/covered.tsv"
  # shellcheck disable=SC2086
  awk '
    /^## / { sec = $0; next }
    sec == "## Lint" && /^- L[0-9]+/ {
      ids = $2; rest = $0; sub(/^- L[0-9]+(\.\.L[0-9]+)?[ \t]+(—|-|--)[ \t]*/, "", rest)
      verdict = rest; sub(/[: ].*$/, "", verdict)
      lo = ids; hi = ids
      if (index(ids, "..")) { lo = substr(ids, 1, index(ids, "..") - 1); hi = substr(ids, index(ids, "..") + 2) }
      sub(/^L/, "", lo); sub(/^L/, "", hi)
      for (i = lo + 0; i <= hi + 0; i++) print "L" i "\t" verdict "\t" rest
    }' $outs /dev/null | sort -t$'\t' -k1,1 -u >"$dir/disposed.tsv"

  sort -u "$dir/hunks.tsv" | comm -23 - "$dir/covered.tsv" >"$dir/gaps.hunks"
  cut -f1 "$dir/lint.tsv" | sort -u | comm -23 - <(cut -f1 "$dir/disposed.tsv") >"$dir/gaps.lint"

  local bad=0
  awk -F'\t' 'FNR == NR { cert[$1] = $2; next }
    !($2 == "kept" || $2 == "rejected" || $2 == "covered") { print "✖ " $1 ": unknown verdict \"" $2 "\" (kept | rejected: <reason> | covered: <comment>)"; next }
    $2 == "rejected" && cert[$1] == "certain" { print "✖ " $1 " is a certain lint row and cannot be rejected — keep it, or name the existing comment that covers it" }
  ' "$dir/lint.tsv" "$dir/disposed.tsv" >"$dir/invalid.txt"
  [[ -s "$dir/invalid.txt" ]] && { cat "$dir/invalid.txt"; bad=1; }

  { cut -f1 "$dir/gaps.hunks"; awk -F'\t' 'FNR == NR { g[$1] = 1; next } ($1 in g) { print $3 }' "$dir/gaps.lint" "$dir/lint.tsv"; } \
    | grep . | sort -u >"$dir/gaps.files"

  local nh nl
  nh=$(grep -c . "$dir/gaps.hunks"); nl=$(grep -c . "$dir/gaps.lint")
  if (( nh == 0 && nl == 0 && bad == 0 && missing_out == 0 )); then
    echo "coverage: complete — $(grep -c . "$dir/hunks.tsv") hunks, $(grep -c . "$dir/lint.tsv") lint rows"
    return 0
  fi
  (( nh )) && { echo "✖ $nh hunk(s) with no coverage line:"; sed 's/	/:/; s/^/    /' "$dir/gaps.hunks"; }
  (( nl )) && { echo "✖ $nl lint row(s) with no disposition:"; sed 's/^/    /' "$dir/gaps.lint" | tr '\n' ' '; echo; }
  echo "gaps written to $dir/gaps.files — dispatch one pr-reviewer with 'shard gaps'"
  return 3
}

# =====================================================
# merge
# =====================================================
lang() {
  case "$1" in
    *.cs) echo csharp ;; *.tsx) echo tsx ;; *.ts) echo typescript ;; *.js|*.mjs) echo javascript ;;
    *.html) echo html ;; *.xml|*.csproj|*.props|*.targets) echo xml ;; *.scss) echo scss ;;
    *.css) echo css ;; *.json) echo json ;; *.sql) echo sql ;; *) echo text ;;
  esac
}

merge() {
  local dir="${1:?usage: review-plan.sh merge <review-dir>}"
  [[ -f "$dir/meta.tsv" ]] || die "$dir is not a prepared review dir"
  local outs out k=0 rec="$dir/records.tsv"
  : >"$rec"
  local SEP=$'\x1f' NL=$'\x1e'

  # A record per finding: path, line, source (shard number, or L for lint),
  # id within its source, repeat_of within its source, body without repeat_of.
  outs=$(outputs "$dir")
  for out in $outs; do
    k=$((k + 1))
    awk -v src="$k" -v SEP="$SEP" -v NL="$NL" '
      function flush() {
        if (id == "") return
        print path SEP line SEP src SEP id SEP rep SEP body
        id = ""; body = ""; path = ""; line = 0; rep = "-"
      }
      /^## / { flush(); sec = $0; next }
      sec != "## Findings" { next }
      /^### F[0-9]+[ \t]*$/ { flush(); id = $2; rep = "-"; body = ""; fence = 0; next }
      id == "" { next }
      /^```/ { fence = !fence }
      !fence && /^path:/ { path = $2 }
      !fence && /^line:/ { line = $2 + 0 }
      !fence && /^repeat_of:/ { rep = $2; next }
      { body = body (body == "" ? "" : NL) $0 }
      END { flush() }
    ' "$out" >>"$rec"
  done

  # Kept lint rows become findings; the first row of a rule is what its later
  # rows repeat.
  local kept="$dir/kept.tsv"
  if [[ -s "$dir/disposed.tsv" ]]; then
    awk -F'\t' 'FNR == NR { if ($2 == "kept") keep[$1] = 1; next } ($1 in keep)' "$dir/disposed.tsv" "$dir/lint.tsv" >"$kept"
  else
    : >"$kept"
  fi
  local first_of="$dir/first.tsv"; : >"$first_of"
  while IFS=$'\t' read -r lid _ path line rule msg code; do
    local rep="-" first body
    first=$(awk -F'\t' -v r="$rule" '$1 == r { print $2; exit }' "$first_of")
    if [[ -n "$first" ]]; then rep="$first"; else printf '%s\t%s\n' "$rule" "$lid" >>"$first_of"; fi
    body="path: $path${NL}line: $line${NL}start_line: -${NL}postable: yes${NL}rule: review-lint: $rule — $msg${NL}\`\`\`$(lang "$path")${NL}$code${NL}\`\`\`"
    printf '%s%s%s%s%s%s%s%s%s%s%s\n' "$path" "$SEP" "$line" "$SEP" "L" "$SEP" "$lid" "$SEP" "$rep" "$SEP" "$body" >>"$rec"
  done <"$kept"

  local merged="$dir/findings.md"
  {
    echo "## Change"
    awk -F'\t' '$1 != "base" { print $1 ": " $2 }' "$dir/meta.tsv"
    echo
    echo "## Findings"
    echo
    if [[ ! -s "$rec" ]]; then
      echo "none"
    else
      sort -t"$SEP" -k1,1 -k2,2n -k3,3 -k4,4V "$rec" | awk -F"$SEP" -v NL="$NL" '
        { n++; rep[n] = $5; src[n] = $3; body[n] = $6; num[$3 ":" $4] = n }
        END {
          for (i = 1; i <= n; i++) {
            r = "-"
            if (rep[i] != "-") {
              rk = (rep[i] ~ /^L/) ? "L:" rep[i] : src[i] ":" rep[i]
              if (rk in num) r = "F" num[rk]
            }
            print "### F" i
            m = split(body[i], b, NL)
            for (j = 1; j <= m; j++) {
              print b[j]
              if (b[j] ~ /^rule:/) print "repeat_of: " r
            }
            print ""
          }
        }'
    fi
    if [[ -s "$dir/gaps.hunks" || -s "$dir/gaps.lint" ]]; then
      echo "## Not covered"
      echo
      sed 's/	/:/; s/^/- /' "$dir/gaps.hunks" 2>/dev/null
      sed 's/^/- lint /' "$dir/gaps.lint" 2>/dev/null
    fi
  } >"$merged"
  echo "MERGED=$merged"
  printf 'FINDINGS=%s\n' "$(grep -c '^### F' "$merged")"
}

case "${1:-}" in
  prepare) shift; prepare "$@" ;;
  check)   shift; check "$@" ;;
  merge)   shift; merge "$@" ;;
  shard)   shift; shard "$@" ;;
  *) sed -n '6,9p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 64 ;;
esac
