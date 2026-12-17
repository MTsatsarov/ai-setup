#!/usr/bin/env bash
set -euo pipefail

# =====================================================
# trace-ticket.sh — resolve a line range back to the PR(s) and ClickUp task(s) behind it
# =====================================================
#
#   trace-ticket.sh <repo-path> <file> [<start>[-<end>]]
#
# Emits one compact JSON object on stdout. Every `gh` response is filtered with
# --jq at the source, so the caller never pays for a 40 KB pull-request payload.
#
# Env:
#   TRACE_NO_CACHE=1     skip the sha->PR memo (default: memo in <repo>/.git)
#   TRACE_MAX_COMMITS    cap on commits walked per range (default 50)
#   TRACE_TICKET_URL     ticket link template with {id}, e.g.
#                        https://acme.atlassian.net/browse/{id}
#                        ({repo} is replaced by the origin's GitHub URL)
#                        (default: https://app.clickup.com/t/{id})
#
# Exit 2 = bad usage. Exit 3 = repo/file problem. Otherwise 0 with JSON.

usage() { echo "usage: trace-ticket.sh <repo-path> <file> [<start>[-<end>]]" >&2; exit 2; }

[ $# -ge 2 ] || usage
REPO="$1"; FILE="$2"; RANGE_ARG="${3:-}"
MAX_COMMITS="${TRACE_MAX_COMMITS:-50}"

command -v git >/dev/null 2>&1 || { echo "git not found" >&2; exit 3; }
command -v jq  >/dev/null 2>&1 || { echo "jq not found" >&2; exit 3; }
git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1 || { echo "not a git repo: $REPO" >&2; exit 3; }

# Normalise the file to a repo-relative path.
TOPLEVEL="$(git -C "$REPO" rev-parse --show-toplevel)"
case "$FILE" in
  /*) REL="${FILE#"$TOPLEVEL"/}" ;;
   *) REL="$FILE" ;;
esac
[ -f "$TOPLEVEL/$REL" ] || { echo "no such file in repo: $REL" >&2; exit 3; }

# --- range -------------------------------------------------------------------
LINES="$(wc -l < "$TOPLEVEL/$REL" | tr -d ' ')"
START=""; END=""
if [ -n "$RANGE_ARG" ]; then
  START="${RANGE_ARG%%-*}"
  END="${RANGE_ARG#*-}"
  [ "$END" = "$RANGE_ARG" ] && END="$START"
  case "$START$END" in *[!0-9]*) usage ;; esac
  [ "$START" -lt 1 ] && START=1
  [ "$END" -gt "$LINES" ] && END="$LINES"
  [ "$START" -gt "$END" ] && START="$END"
fi

# --- tracker ------------------------------------------------------------------
# Rendered from the tracker fragment. ID_PATTERN is the same anchored ERE pr.sh
# validates task ids with, so a key is only ever something pr.sh would accept.
HAS_TRACKER="yes"
ID_PATTERN='^[a-z0-9]{6,12}$'
TEXT_RE='(\[|CU-|app\.clickup\.com/t/([0-9]+/)?)[a-z0-9]{6,12}'
TICKET_URL="${TRACE_TICKET_URL:-https://app.clickup.com/t/{id}}"
BASE_BRANCH='main'

# --- repo slug for the GitHub API --------------------------------------------
REMOTE_URL="$(git -C "$REPO" remote get-url origin 2>/dev/null || echo '')"
SLUG="$(printf '%s' "$REMOTE_URL" | sed -E 's#\.git$##; s#^.*github\.com[:/]##')"
case "$SLUG" in */*) : ;; *) SLUG="" ;; esac
REPO_URL=""
[ -n "$SLUG" ] && REPO_URL="https://github.com/$SLUG"
# A ticket link template may name the repo ({repo}), as GitHub issue links do.
# Without an origin on GitHub there is no repo to name, so no link at all.
case "$TICKET_URL" in
  *'{repo}'*) if [ -n "$REPO_URL" ]; then TICKET_URL="${TICKET_URL//'{repo}'/$REPO_URL}"; else TICKET_URL=""; fi ;;
esac

GH_OK=0
if [ -n "$SLUG" ] && command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
  GH_OK=1
fi

# --- memo cache: kind \t key \t value -----------------------------------------
# Lives inside .git, so it is never tracked and never shows in `git status`.
# A merged commit's PR association is immutable, so entries never go stale.
CACHE=""
if [ "${TRACE_NO_CACHE:-0}" != "1" ]; then
  CACHE="$(git -C "$REPO" rev-parse --absolute-git-dir)/trace-ticket-cache.tsv"
  [ -f "$CACHE" ] || : > "$CACHE"
fi
cache_get() { [ -n "$CACHE" ] || return 0; awk -F'\t' -v t="$1" -v k="$2" '$1==t && $2==k {print $3; exit}' "$CACHE" 2>/dev/null || true; }
cache_put() { [ -n "$CACHE" ] || return 0; printf '%s\t%s\t%s\n' "$1" "$2" "$3" >> "$CACHE" || true; }

TMP="$(mktemp -d 2>/dev/null || mktemp -d -t trace)"
trap 'rm -rf "$TMP"' EXIT

# --- 1. line history ---------------------------------------------------------
# `git log -L` gives every commit that touched the range, newest first, and
# follows it through renames. Plain `git blame` names only the last commit to
# touch a line, which is frequently a reformat rather than the origin.
if [ -n "$START" ]; then
  git -C "$REPO" log -L "$START,$END:$REL" -s --pretty=format:'%H' -n "$MAX_COMMITS" 2>/dev/null \
    | grep -E '^[0-9a-f]{7,40}$' > "$TMP/shas" || true
else
  git -C "$REPO" log --follow -s --pretty=format:'%H' -n "$MAX_COMMITS" -- "$REL" 2>/dev/null \
    | grep -E '^[0-9a-f]{7,40}$' > "$TMP/shas" || true
fi
awk '!seen[$0]++' "$TMP/shas" > "$TMP/shas.u" && mv "$TMP/shas.u" "$TMP/shas"

if [ ! -s "$TMP/shas" ]; then
  jq -n --arg file "$REL" --arg range "${RANGE_ARG:-whole-file}" \
    '{file:$file, range:$range, commits:[], tickets:[], prs:[], unresolved:[],
      note:"no commit history for this range — the lines may be uncommitted"}'
  exit 0
fi

ROOTS="$(git -C "$REPO" rev-list --max-parents=0 HEAD 2>/dev/null || true)"

# --- key extraction ------------------------------------------------------------
# Two sources, both deliberately narrow. A generic [A-Z]+-[0-9]+ over free text
# matches UTF-8, SHA-256 and ISO-8601; a ClickUp-shaped [a-z0-9]{6,12} matches
# most English words. So a key counts only when it sits where a convention put it:
#
#   structural  the task segment of a {user}/{task}/{slug} branch, or a leading
#               "[KEY]" in a PR title or squash subject — exactly what pr.sh
#               writes. Validated against ID_PATTERN, and required to contain a
#               digit so that "user/feature/x" never yields the key "feature".
#   marked      inside free text, only after an explicit marker (TEXT_RE): a
#               bracket, a tracker URL, "Closes KEY", a tracker's own prefix.
key_ok() { printf '%s' "$1" | grep -Eq "$ID_PATTERN" && printf '%s' "$1" | grep -q '[0-9]'; }

structural_keys() {   # $1 = branch name (may be empty), $2 = title/subject
  [ -n "$HAS_TRACKER" ] || return 0
  local out="" seg
  if [ -n "$1" ] && [ "$(printf '%s' "$1" | awk -F/ '{print NF}')" -ge 3 ]; then
    seg="$(printf '%s' "$1" | cut -d/ -f2)"
    key_ok "$seg" && out="$seg"
  fi
  for seg in $(printf '%s' "$2" | grep -oE '^(\[[^]]+\][[:space:]]*)+' | grep -oE '\[[^]]+\]' | tr -d '[]'); do
    key_ok "$seg" && out="$out${out:+ }$seg"
  done
  printf '%s' "$out"
}

marked_keys() {       # $1 = free text
  [ -n "$HAS_TRACKER" ] && [ -n "$TEXT_RE" ] || return 0
  local m k out=""
  while IFS= read -r m; do
    [ -n "$m" ] || continue
    k="$(printf '%s' "$m" | grep -oE "${ID_PATTERN#^}" || true)"
    [ -n "$k" ] && key_ok "$k" && out="$out${out:+ }$k"
  done <<EOF_KEYS
$(printf '%s' "$1" | grep -oE "$TEXT_RE" 2>/dev/null || true)
EOF_KEYS
  printf '%s' "$out"
}

join_keys() { tr ' ' '\n' | grep -v '^$' | sort -u | paste -sd, - || true; }

# Merges that bring the base branch INTO a feature branch carry no decision of
# their own; a feature merged by a merge commit is still walked through its own
# commits, which `git log -L` lists.
is_base_merge() {
  printf '%s' "$1" | grep -qE "^Merge (branch '${BASE_BRANCH}'|remote-tracking branch '[^']*/${BASE_BRANCH}'|pull request #[0-9]+ from [^ /]+/${BASE_BRANCH}\$)"
}

pr_from_subject() {
  printf '%s' "$1" | sed -n -E 's/.*\(#([0-9]+)\)$/\1/p; s/^Merge pull request #([0-9]+) from .*/\1/p' | head -1
}

# --- 2. per-commit resolution ------------------------------------------------
: > "$TMP/rows"      # sha \t date \t author \t subject \t pr \t tickets \t source \t confidence
: > "$TMP/need_pr"

while IFS= read -r sha; do
  [ -n "$sha" ] || continue
  meta="$(git -C "$REPO" log -1 --date=short --pretty=format:'%ad%x09%an%x09%s' "$sha")"
  date="$(printf '%s' "$meta" | cut -f1)"
  author="$(printf '%s' "$meta" | cut -f2)"
  subject="$(printf '%s' "$meta" | cut -f3-)"

  if is_base_merge "$subject"; then
    printf '%s\t%s\t%s\t%s\t\t\tbase-merge\tskip\n' "$sha" "$date" "$author" "$subject" >> "$TMP/rows"
    continue
  fi
  if printf '%s\n' "$ROOTS" | grep -qx "$sha"; then
    printf '%s\t%s\t%s\t%s\t\t\troot-commit\tinfo\n' "$sha" "$date" "$author" "$subject" >> "$TMP/rows"
    continue
  fi

  body="$(git -C "$REPO" log -1 --pretty=format:'%b' "$sha")"
  merged_branch="$(printf '%s' "$subject" | sed -n -E 's/^Merge pull request #[0-9]+ from [^/]+\/(.*)$/\1/p')"
  tickets="$( { structural_keys "$merged_branch" "$subject"; echo; marked_keys "$subject $body"; } | join_keys)"
  pr="$(pr_from_subject "$subject")"
  source=""
  [ -n "$tickets" ] && source="commit-message"
  [ -n "$pr" ] && [ -z "$source" ] && source="squash-subject"
  [ -n "$pr" ] && [ -n "$tickets" ] && source="squash-subject+message"

  if [ -z "$pr" ]; then
    cached="$(cache_get S "$sha")"
    if [ -n "$cached" ]; then
      pr="$cached"; source="${source:-cache}"
    else
      printf '%s\n' "$sha" >> "$TMP/need_pr"
    fi
  fi

  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t\n' \
    "$sha" "$date" "$author" "$subject" "$pr" "$tickets" "$source" >> "$TMP/rows"
done < "$TMP/shas"

# --- 3. commit -> PR, then PR -> keys -----------------------------------------
if [ "$GH_OK" -eq 1 ]; then
  OWNER="${SLUG%%/*}"; NAME="${SLUG##*/}"

  # Round 1: commits with no PR number yet — batched through GraphQL past a
  # handful, so a wide range costs one round trip instead of N.
  if [ -s "$TMP/need_pr" ]; then
    : > "$TMP/sha_pr"
    NEED="$(wc -l < "$TMP/need_pr" | tr -d ' ')"
    if [ "$NEED" -gt 5 ]; then
      q='query($owner:String!,$repo:String!){repository(owner:$owner,name:$repo){'
      i=0
      while IFS= read -r sha; do
        q="$q c$i: object(oid:\"$sha\"){... on Commit{associatedPullRequests(first:1){nodes{number title headRefName}}}}"
        i=$((i+1))
      done < "$TMP/need_pr"
      q="$q }}"
      gh api graphql -f query="$q" -F owner="$OWNER" -F repo="$NAME" \
        --jq '.data.repository | to_entries[] | [.key, (.value.associatedPullRequests.nodes[0].number // ""), (.value.associatedPullRequests.nodes[0].headRefName // ""), (.value.associatedPullRequests.nodes[0].title // "")] | @tsv' \
        2>/dev/null > "$TMP/gql" || true
      i=0
      while IFS= read -r sha; do
        line="$(awk -F'\t' -v a="c$i" '$1==a {print; exit}' "$TMP/gql" 2>/dev/null || true)"
        prnum="$(printf '%s' "$line" | cut -f2)"
        k="$(structural_keys "$(printf '%s' "$line" | cut -f3)" "$(printf '%s' "$line" | cut -f4)" | join_keys)"
        [ -n "$prnum" ] && printf '%s\t%s\t%s\n' "$sha" "$prnum" "$k" >> "$TMP/sha_pr"
        i=$((i+1))
      done < "$TMP/need_pr"
    else
      while IFS= read -r sha; do
        prnum="$(gh api "repos/$SLUG/commits/$sha/pulls" --jq '.[0].number // empty' 2>/dev/null || true)"
        [ -n "$prnum" ] && printf '%s\t%s\t\n' "$sha" "$prnum" >> "$TMP/sha_pr"
      done < "$TMP/need_pr"
    fi

    while IFS="$(printf '\t')" read -r sha prnum inline_keys; do
      [ -n "$prnum" ] || continue
      cache_put S "$sha" "$prnum"
      awk -F'\t' -v OFS='\t' -v s="$sha" -v p="$prnum" -v t="$inline_keys" \
        '$1==s { $5=p; if ($6=="" && t!="") { $6=t; $7="pr-head-ref" } else if ($7=="") $7="pr-lookup" } {print}' \
        "$TMP/rows" > "$TMP/rows.n" && mv "$TMP/rows.n" "$TMP/rows"
    done < "$TMP/sha_pr"
  fi

  # Round 2: rows that have a PR but still no key. A squash subject is exactly
  # this case: "Add orders (#78)" carries no key, while the PR's own branch
  # "{user}/{task}/add-orders" does. Skipped entirely without a tracker.
  if [ -n "$HAS_TRACKER" ]; then
    awk -F'\t' '$6=="" && $5!="" {print $5}' "$TMP/rows" | sort -un > "$TMP/need_keys"
    : > "$TMP/pr_keys"
    : > "$TMP/need_fetch"
    while IFS= read -r prnum; do
      [ -n "$prnum" ] || continue
      if [ -n "$CACHE" ] && awk -F'\t' -v k="$prnum" '$1=="P" && $2==k {f=1} END {exit !f}' "$CACHE"; then
        printf '%s\t%s\n' "$prnum" "$(cache_get P "$prnum")" >> "$TMP/pr_keys"
      else
        printf '%s\n' "$prnum" >> "$TMP/need_fetch"
      fi
    done < "$TMP/need_keys"

    # Branch + title + body in one go — the body is where "Closes KEY" lives
    # when neither the branch nor the title carries the key.
    if [ -s "$TMP/need_fetch" ]; then
      q='query($owner:String!,$repo:String!){repository(owner:$owner,name:$repo){'
      while IFS= read -r prnum; do
        q="$q p$prnum: pullRequest(number:$prnum){number headRefName title body}"
      done < "$TMP/need_fetch"
      q="$q }}"
      gh api graphql -f query="$q" -F owner="$OWNER" -F repo="$NAME" \
        --jq '.data.repository | to_entries[] | select(.value != null) | [(.value.number|tostring), (.value.headRefName // ""), (.value.title // ""), ((.value.body // "") | gsub("[\n\t\r]"; " "))] | @tsv' \
        2>/dev/null > "$TMP/gqlpr" || true
      while IFS="$(printf '\t')" read -r prnum ref title body; do
        [ -n "$prnum" ] || continue
        k="$( { structural_keys "$ref" "$title"; echo; marked_keys "$title $body"; } | join_keys)"
        printf '%s\t%s\n' "$prnum" "$k" >> "$TMP/pr_keys"
        cache_put P "$prnum" "$k"        # only what was fetched — cached rows are already there
      done < "$TMP/gqlpr"
    fi

    while IFS="$(printf '\t')" read -r prnum k; do
      [ -n "$prnum" ] || continue
      [ -n "$k" ] || continue
      awk -F'\t' -v OFS='\t' -v p="$prnum" -v t="$k" \
        '$5==p && $6=="" { $6=t; $7="pr-metadata" } {print}' \
        "$TMP/rows" > "$TMP/rows.n" && mv "$TMP/rows.n" "$TMP/rows"
    done < "$TMP/pr_keys"
  fi
fi

# --- 4. confidence + JSON ----------------------------------------------------
# Confidence describes TICKET resolution, not PR resolution. A commit that reached
# a PR but whose PR names no key is "pr-only" — still evidence, never a dead end.
awk -F'\t' -v OFS='\t' '{
  if ($8=="") {
    if ($6!="") $8="high";
    else if ($5!="") $8="pr-only";
    else $8="none";
  }
  print
}' "$TMP/rows" > "$TMP/rows.c" && mv "$TMP/rows.c" "$TMP/rows"

jq -R -s \
  --arg file "$REL" \
  --arg range "${RANGE_ARG:-whole-file}" \
  --arg repoUrl "$REPO_URL" \
  --arg ticketUrl "$TICKET_URL" \
  --argjson tracker "$([ -n "$HAS_TRACKER" ] && echo true || echo false)" \
  --argjson ghok "$GH_OK" '
  def tlink: . as $id | if $ticketUrl == "" then null else ($ticketUrl | split("{id}") | join($id)) end;
  def plink: $repoUrl + "/pull/" + (.|tostring);
  def row: split("\t") | {
    sha: .[0], date: .[1], author: .[2], subject: .[3],
    pr: (if .[4]=="" then null else (.[4]|tonumber) end),
    prUrl: (if .[4]=="" or $repoUrl=="" then null else ($repoUrl + "/pull/" + .[4]) end),
    tickets: (if .[5]=="" then [] else (.[5]|split(",")) end),
    source: .[6], confidence: .[7]
  } | .ticketUrls = [.tickets[] | tlink | select(. != null)];
  [ split("\n")[] | select(length>0) | row ]
  | (map(select(.source!="base-merge"))) as $real
  | {
      file: $file,
      range: $range,
      ghAvailable: ($ghok==1),
      trackerConfigured: $tracker,
      introducedBy: ($real | last),
      lastChangedBy: ($real | first),
      commits: .,
      tickets: ([$real[].tickets[]] | unique),
      ticketUrls: ([$real[].tickets[]] | unique | map(tlink) | map(select(. != null))),
      prs: ([$real[].pr | select(.!=null)] | unique),
      prUrls: (if $repoUrl=="" then [] else ([$real[].pr | select(.!=null)] | unique | map(plink)) end),
      prOnly: ([$real[] | select(.confidence=="pr-only") | .sha]),
      unresolved: ([$real[] | select(.confidence=="none") | .sha]),
      rootCommit: ([$real[] | select(.source=="root-commit") | .sha])
    }
' "$TMP/rows"
