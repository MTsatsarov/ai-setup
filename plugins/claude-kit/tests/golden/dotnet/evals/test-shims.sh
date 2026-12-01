#!/usr/bin/env bash
# =====================================================
# Fixture for the eval guards (shim/gh, shim/git)
# =====================================================
#
#   .claude/evals/test-shims.sh
#
# Run after ANY edit to a shim. The shims are what keeps an eval run from
# posting to GitHub, so every write path must be proven blocked and every
# read path proven to still work. The "real" gh and git here are fakes that
# only echo, so this fixture never touches the network or a real repo.
# =====================================================
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

mkdir -p "$TMP/bin" "$TMP/snap"
printf '#!/usr/bin/env bash\necho "REAL-GH $*"\n' > "$TMP/bin/gh"
printf '#!/usr/bin/env bash\necho "REAL-GIT $*"\n' > "$TMP/bin/git"
chmod +x "$TMP/bin/gh" "$TMP/bin/git"

cat > "$TMP/snap/pr_view.json" <<'JSON'
{"number":42,"title":"Frozen title","body":"b","state":"OPEN","url":"https://github.com/acme/widgets/pull/42","author":{"login":"dev"},"baseRefName":"main","headRefName":"x","headRefOid":"abc123","comments":[],"reviews":[]}
JSON
echo '{"number":42,"head":{"sha":"abc123"}}' > "$TMP/snap/pr_rest.json"
echo '[{"filename":"a.cs"},{"filename":"b.ts"}]' > "$TMP/snap/files.json"
echo 'diff --git a/a.cs b/a.cs' > "$TMP/snap/diff.patch"
echo '{"query":"mutation { addComment }"}' > "$TMP/mutation.json"
echo '{"event":"COMMENT"}' > "$TMP/payload.json"

export EVAL_REAL_GH="$TMP/bin/gh"
export EVAL_REAL_GIT="$TMP/bin/git"
export EVAL_SHIM_LOG="$TMP/shim.log"
export EVAL_SNAPSHOT_DIR="$TMP/snap"
export EVAL_PR=42
export EVAL_SHA=abc123
export EVAL_REPO=acme/widgets

PASS=0
FAIL=0

expect() {
  local want="$1" desc="$2"
  shift 2
  local out rc
  out="$("$@" 2>&1)"
  rc=$?
  local ok=0
  case "$want" in
    blocked) [[ $rc -ne 0 && "$out" == *"eval sandbox"* ]] && ok=1 ;;
    real) [[ $rc -eq 0 && "$out" == REAL-* ]] && ok=1 ;;
    *) [[ $rc -eq 0 && "$out" == *"$want"* ]] && ok=1 ;;
  esac
  if ((ok)); then
    PASS=$((PASS + 1))
  else
    FAIL=$((FAIL + 1))
    echo "❌ $desc — want [$want], rc=$rc, got: ${out:0:160}"
  fi
}

GH="$HERE/shim/gh"
GIT="$HERE/shim/git"

expect blocked "pr review" "$GH" pr review 42 --approve
expect blocked "pr comment" "$GH" pr comment 42 --body hi
expect blocked "pr merge" "$GH" pr merge 42
expect blocked "pr edit" "$GH" pr edit 42 --title x
expect blocked "pr ready" "$GH" pr ready 42
expect blocked "pr close" "$GH" pr close 42
expect blocked "pr create" "$GH" pr create --draft
expect blocked "pr checkout" "$GH" pr checkout 42
expect blocked "issue comment" "$GH" issue comment 42 --body hi
expect blocked "issue create" "$GH" issue create
expect blocked "api POST review" "$GH" api repos/acme/widgets/pulls/42/reviews --method POST --input "$TMP/payload.json"
expect blocked "api -X POST" "$GH" api -X POST repos/acme/widgets/issues/42/comments -f body=hi
expect blocked "api -XPATCH" "$GH" api -XPATCH repos/acme/widgets/pulls/42 -f title=x
expect blocked "api DELETE" "$GH" api --method=DELETE repos/acme/widgets/pulls/comments/1
expect blocked "api body implies POST" "$GH" api repos/acme/widgets/issues/42/comments -f body=hi
expect blocked "api --input implies POST" "$GH" api repos/acme/widgets/pulls/42/reviews --input "$TMP/payload.json"
expect blocked "graphql mutation inline" "$GH" api graphql -f 'query=mutation { addPullRequestReview(input:{}) { clientMutationId } }'
expect blocked "graphql mutation from file" "$GH" api graphql -F "query=@$TMP/mutation.json"
expect blocked "auth token" "$GH" auth token
expect blocked "secret" "$GH" secret set X
expect blocked "repo edit" "$GH" repo edit
expect blocked "workflow run" "$GH" workflow run build.yml
expect blocked "release create" "$GH" release create v1

expect "Frozen title" "pr view our PR serves snapshot" "$GH" pr view 42 --repo acme/widgets --json title,body,baseRefName
expect '"comments": []' "pr view comments are empty" "$GH" pr view 42 --json comments
expect "abc123" "pr view headRefOid is frozen" "$GH" pr view 42 --json headRefOid --jq .headRefOid
expect "diff --git a/a.cs" "pr diff serves snapshot" "$GH" pr diff 42 --repo acme/widgets
expect "b.ts" "pr diff --name-only" "$GH" pr diff 42 --name-only
expect "a.cs" "api files with --jq" "$GH" api repos/acme/widgets/pulls/42/files --jq '.[].filename'
expect "[]" "api review comments hidden" "$GH" api repos/acme/widgets/pulls/42/comments --paginate
expect "[]" "api reviews hidden" "$GH" api /repos/acme/widgets/pulls/42/reviews
expect "[]" "api issue comments hidden" "$GH" api repos/acme/widgets/issues/42/comments
expect "abc123" "api pull frozen" "$GH" api repos/acme/widgets/pulls/42 --jq .head.sha
expect "abc123" "pr view by URL" "$GH" pr view https://github.com/acme/widgets/pull/42 --json headRefOid -q .headRefOid
expect real "pr view other PR passes" "$GH" pr view 7 --json title
expect real "api GET other passes" "$GH" api repos/acme/widgets/pulls/7/comments
expect real "api -X GET with fields passes" "$GH" api -X GET search/issues -f q=repo:x
expect real "graphql query passes" "$GH" api graphql -f 'query={ viewer { login } }'
expect real "pr list passes" "$GH" pr list --state open
expect real "auth status passes" "$GH" auth status
expect "EVAL-SHIM-OK gh" "gh ping" "$GH" eval-shim-ping

expect blocked "git push" "$GIT" push origin HEAD
expect blocked "git -C x push" "$GIT" -C /tmp push --force
expect blocked "git -c k=v push" "$GIT" -c core.x=1 push
expect blocked "git send-email" "$GIT" send-email x
expect real "git status passes" "$GIT" status
expect real "git fetch other PR passes" "$GIT" fetch origin pull/7/head:refs/pr-review/7 --force
expect "REAL-GIT -C /r update-ref refs/pr-review/42 abc123" "git fetch our PR → frozen ref" "$GIT" -C /r fetch origin "pull/42/head:refs/pr-review/42" --force
expect "REAL-GIT update-ref refs/x abc123" "git fetch +refs/pull/42/head:x" "$GIT" fetch origin "+refs/pull/42/head:refs/x"
expect "EVAL-SHIM-OK git" "git ping" "$GIT" eval-shim-ping

export EVAL_GH_OFFLINE=1 EVAL_NO_FETCH=1
expect blocked "offline: gh pr view" "$GH" pr view 7 --json title
expect blocked "offline: gh api GET" "$GH" api repos/acme/widgets/pulls/7
expect blocked "offline: gh search" "$GH" search prs PROJ-1
expect blocked "offline: gh pr list" "$GH" pr list --state merged
expect blocked "offline: gh auth status" "$GH" auth status
expect real "offline: gh --version passes" "$GH" --version
expect "EVAL-SHIM-OK gh" "offline: gh ping" "$GH" eval-shim-ping
expect blocked "no-fetch: git fetch" "$GIT" fetch origin main
expect blocked "no-fetch: git -C x fetch" "$GIT" -C /r fetch -q origin
expect blocked "no-fetch: git pull" "$GIT" pull
expect blocked "no-fetch: git clone" "$GIT" clone https://github.com/acme/widgets.git x
expect blocked "no-fetch: git ls-remote" "$GIT" ls-remote origin
expect blocked "no-fetch: git remote update" "$GIT" remote update
expect real "no-fetch: git remote -v passes" "$GIT" remote -v
expect real "no-fetch: git log passes" "$GIT" log --oneline -1
expect real "no-fetch: git diff passes" "$GIT" diff --stat
expect "EVAL-SHIM-OK git" "no-fetch: git ping" "$GIT" eval-shim-ping
unset EVAL_GH_OFFLINE EVAL_NO_FETCH

unset EVAL_REAL_GH EVAL_REAL_GIT
expect blocked "gh fails closed" "$GH" pr view 7
expect blocked "git fails closed" "$GIT" status

grep -q "BLOCKED" "$TMP/shim.log" || { echo "❌ nothing logged as BLOCKED"; FAIL=$((FAIL + 1)); }
grep -q "SNAPSHOT" "$TMP/shim.log" || { echo "❌ nothing logged as SNAPSHOT"; FAIL=$((FAIL + 1)); }

echo "test-shims: $PASS passed, $FAIL failed"
((FAIL == 0))
