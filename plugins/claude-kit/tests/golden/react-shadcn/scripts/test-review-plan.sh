#!/usr/bin/env bash
# =====================================================
# Fixture for review-plan.sh — shard, check and merge
# =====================================================
#
#   .claude/scripts/test-review-plan.sh
#
# Run this after ANY edit to review-plan.sh or to the output format in
# agents/pr-reviewer.md. `prepare` needs gh and a real PR, so it is not covered
# here; everything it hands on — the shards, and what check and merge make of
# the agents' outputs — is.
# =====================================================
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLAN="$HERE/review-plan.sh"
[[ -x "$PLAN" ]] || { echo "❌ $PLAN is not executable"; exit 1; }

PASS=0
FAIL=0
TMP=$(mktemp -d "${TMPDIR:-/tmp}/review-plan-test.XXXXXX")
if [[ -n "${KEEP:-}" ]]; then echo "$TMP" >&2; else trap 'rm -rf "$TMP"' EXIT; fi

ok()   { PASS=$((PASS+1)); }
fail() { FAIL=$((FAIL+1)); printf '  ✗ %s\n' "$1"; [[ -n "${2:-}" ]] && printf '%s\n' "$2" | sed 's/^/        /'; }
expect() { if [[ "$2" == "$3" ]]; then ok; else fail "$1 — want [$3], got [$2]"; fi; }

SRC='src/ReactShadcn.Api'
TESTS='tests/ReactShadcn.Tests'

# --- sharding ----------------------------------------------------------------
D="$TMP/small"; mkdir -p "$D"
for i in $(seq 1 29); do printf '%s/f%02d.x\t50\n' "$SRC" "$i"; done >"$D/files.tsv"
expect "29 files, 1450 lines stay one shard" "$("$PLAN" shard "$D/files.tsv" "$D")" "1"
expect "the one shard holds every file" "$(grep -c . "$D/shard-1.files")" "29"

D="$TMP/lines"; mkdir -p "$D"
printf '%s/A.x\t800\n%s/B.x\t750\n' "$SRC" "$SRC" >"$D/files.tsv"
expect "2 files but 1550 lines split" "$("$PLAN" shard "$D/files.tsv" "$D")" "2"

D="$TMP/big"; mkdir -p "$D"
{
  for i in $(seq 1 38); do printf '%s/feature/F%02d.x\t34\n' "$SRC" "$i"; done
  for i in $(seq 1 8); do printf '%s/T%02d.x\t168\n' "$TESTS" "$i"; done
  for i in $(seq 1 26); do printf 'apps/web/src/t/f%02d.x\t126\n' "$i"; done
  printf 'docs/notes.md\t60\n'
} >"$D/files.tsv"
N=$("$PLAN" shard "$D/files.tsv" "$D")
expect "74 files, 6000 lines: capped at 4 shards" "$N" "4"
ALL=$(cat "$D"/shard-*.files | sort)
expect "every file is in exactly one shard" "$(cut -f1 "$D/files.tsv" | sort | diff - <(printf '%s\n' "$ALL") >/dev/null && echo yes)" "yes"
expect "a file no area owns rides in shard 1" "$(grep -c '^docs/notes.md$' "$D/shard-1.files")" "1"
MAXF=$(for f in "$D"/shard-*.files; do grep -c . "$f"; done | sort -n | tail -1)
if (( MAXF <= 30 )); then ok; else fail "a shard holds $MAXF files"; fi
MIXED=$(for f in "$D"/shard-*.files; do grep -c '^apps/web/src/' "$f"; done | awk '$1 > 0' | grep -c .)
expect "the frontend files fill their own shards" "$MIXED" "2"

# --- coverage check ----------------------------------------------------------
D="$TMP/run"; mkdir -p "$D"
printf 'pr\t4400\ntitle\tAdd X\nheadRefName\tu/T-1/x\nbaseRefName\tmain\nworktree\t/w/pr-4400\nbase\tabc\n' >"$D/meta.tsv"
printf 'src/A.cs\nsrc/B.cs\n' >"$D/shard-1.files"
printf 'web/x.ts\n' >"$D/shard-2.files"
printf 'src/A.cs\t+10\nsrc/A.cs\t+40\nsrc/B.cs\t+1\nweb/x.ts\t+5\n' >"$D/hunks.tsv"
printf 'L1\tcertain\tsrc/A.cs\t12\tcomment-cs\tA code comment.\t// x\nL2\tcandidate\tsrc/B.cs\t3\tfq-type\tA fully-qualified type name.\tSystem.Text.Json.X y;\nL3\tcertain\tweb/x.ts\t6\tconsole\tconsole.log left in.\tconsole.log(a);\nL4\tcertain\tweb/x.ts\t9\tconsole\tconsole.log left in.\tconsole.log(b);\n' >"$D/lint.tsv"

cat >"$D/out-1.md" <<'EOF'
## Findings

### F1
path: src/B.cs
line: 7
start_line: -
postable: yes
rule: backend-code-quality: N+1 query in a loop
repeat_of: -
```csharp
foreach (var x in xs) { await this.Get(x); }
```

### F2
path: src/A.cs
line: 44
start_line: -
postable: yes
rule: reuse: ActiveSpecification already filters this
repeat_of: -
```csharp
.Where(x => x.IsActive)
```

### F3
path: src/B.cs
line: 9
start_line: -
postable: yes
rule: backend-code-quality: N+1 query in a loop
repeat_of: F1
```csharp
foreach (var y in ys) { await this.Get(y); }
```

## Coverage

- src/A.cs:+10 — clean
- `src/A.cs:+40` — F2
- src/B.cs:+1 — F1, F3

## Lint

- L1 — kept
- L2 — rejected: a name clash with Demo.X.Json
EOF
cat >"$D/out-2.md" <<'EOF'
## Findings

none

## Coverage

## Lint

- L3..L4 — kept
EOF

OUT=$("$PLAN" check "$D"); RC=$?
expect "a missing hunk fails the check" "$RC" "3"
expect "the missing hunk is named" "$(cat "$D/gaps.hunks")" "web/x.ts	+5"
expect "its file goes to the gaps agent" "$(cat "$D/gaps.files")" "web/x.ts"
expect "a range answers every row in it" "$(grep -c . "$D/gaps.lint")" "0"

printf '## Findings\n\nnone\n\n## Coverage\n\n- web/x.ts:+5 — clean\n\n## Lint\n' >"$D/out-gaps.md"
OUT=$("$PLAN" check "$D"); RC=$?
expect "the gaps agent completes the coverage" "$RC" "0"

cp "$D/out-1.md" "$TMP/out-1.keep"
sed 's/^- L1 — kept$/- L1 — rejected: looks fine/' "$TMP/out-1.keep" >"$D/out-1.md"
OUT=$("$PLAN" check "$D"); RC=$?
expect "a rejected certain row fails the check" "$RC" "3"
if grep -q "L1 is a certain lint row" <<<"$OUT"; then ok; else fail "the rejection is not named" "$OUT"; fi
cp "$TMP/out-1.keep" "$D/out-1.md"

rm "$D/out-2.md"
OUT=$("$PLAN" check "$D"); RC=$?
expect "a shard with no output fails the check" "$RC" "3"
if grep -q "shard 2 wrote no output" <<<"$OUT"; then ok; else fail "the silent shard is not named" "$OUT"; fi
printf '## Findings\n\nnone\n\n## Coverage\n\n## Lint\n\n- L3..L4 — kept\n' >"$D/out-2.md"
"$PLAN" check "$D" >/dev/null

# --- merge -------------------------------------------------------------------
"$PLAN" merge "$D" >/dev/null
M="$D/findings.md"
expect "agent findings and kept lint rows, nothing rejected" "$(grep -c '^### F' "$M")" "6"
expect "numbered in file order" "$(grep '^path:' "$M" | sed 's/path: //' | tr '\n' ' ')" "src/A.cs src/A.cs src/B.cs src/B.cs web/x.ts web/x.ts "
expect "repeat_of follows its finding's new number" "$(awk '/^### F/ { f = $2 } /^repeat_of: F/ { print f "->" $2 }' "$M" | tr '\n' ' ')" "F4->F3 F6->F5 "
if grep -q '^rule: review-lint: comment-cs — A code comment.$' "$M" && grep -q '^// x$' "$M"; then ok; else fail "a kept lint row is not a finding with its code" "$(cat "$M")"; fi
if grep -q 'System.Text.Json.X' "$M"; then fail "a rejected candidate reached the findings"; else ok; fi
if grep -q '^worktree: /w/pr-4400$' "$M" && ! grep -q '^base:' "$M"; then ok; else fail "the change header is wrong" "$(sed -n 1,8p "$M")"; fi
if grep -q '^## Not covered' "$M"; then fail "a complete review reports gaps"; else ok; fi

rm "$D/out-gaps.md"; "$PLAN" check "$D" >/dev/null; "$PLAN" merge "$D" >/dev/null
if grep -q '^- web/x.ts:+5$' "$M"; then ok; else fail "a gap left after the check is not listed under Not covered" "$(cat "$M")"; fi

echo ""
if [[ $FAIL -eq 0 ]]; then
  echo "✅ review-plan: $PASS/$PASS cases passed"
  exit 0
fi
echo "❌ review-plan: $FAIL of $((PASS+FAIL)) cases FAILED"
exit 1
