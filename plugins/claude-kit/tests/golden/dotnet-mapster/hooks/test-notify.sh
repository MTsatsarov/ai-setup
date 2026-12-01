#!/usr/bin/env bash
# =====================================================
# Fixture for notify.sh
# =====================================================
#
#   .claude/hooks/test-notify.sh
#
# Run this after ANY edit to the hook. It runs the hook in dry-run mode
# (KIT_NOTIFY_DRY_RUN=1), so nothing is shown on screen: it checks the text
# taken from the hook's JSON, the fallback when there is none, the exit code
# (always 0 — a notification must never fail a session), the notifier chosen
# for this machine, and that settings.json wires the hook with a timeout.
# =====================================================
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOK="$DIR/notify.sh"
SETTINGS="$DIR/../settings.json"
[[ -x "$HOOK" ]] || { echo "❌ $HOOK is not executable"; exit 1; }
command -v jq >/dev/null 2>&1 || { echo "❌ jq is required by this fixture (the hook itself works without it)"; exit 1; }

WANT_TITLE='Mapster'\''s shop $(x)'
PASS=0
FAIL=0
ok()  { PASS=$((PASS+1)); printf '  ok    %s\n' "$1"; }
bad() { FAIL=$((FAIL+1)); printf '  FAIL  %s\n' "$1"; [[ -n "${2:-}" ]] && printf '        %s\n' "$2"; }

run() { printf '%s' "$1" | KIT_NOTIFY_DRY_RUN=1 "$HOOK" 2>&1; }
# The dry run prints the message last, so a message runs to the end of the output
# (several lines if it has several); every other value is one line.
field() {
  if [[ "$2" == message ]]; then
    printf '%s\n' "$1" | sed -n '/^message=/,$p' | sed '1s/^message=//'
  else
    printf '%s\n' "$1" | sed -n "s/^$2=//p"
  fi
}

check_message() {
  local label="$1" input="$2" want="$3" out rc
  out=$(run "$input"); rc=$?
  if [[ $rc -ne 0 ]]; then bad "$label" "exit $rc"; return; fi
  [[ "$(field "$out" message)" == "$want" ]] && ok "$label" || bad "$label" "got: $(field "$out" message)"
}

echo "message"
check_message "plain message" '{"message":"Claude needs your permission to use Bash"}' "Claude needs your permission to use Bash"
TRICKY='Quotes '"'"'single'"'"' "double" $(touch x) `touch y` \back\slash ; & | кирилица ✓'
TRICKY_JSON=$(jq -n --arg m "$TRICKY" '{message:$m}')
check_message "shell and PowerShell metacharacters kept verbatim" "$TRICKY_JSON" "$TRICKY"
MULTI=$'line one\nline two\ntitle=not a key'
check_message "multi-line message kept whole" "$(jq -n --arg m "$MULTI" '{message:$m}')" "$MULTI"
check_message "message starting with - kept verbatim" '{"message":"-u critical --help"}' "-u critical --help"
check_message "no message field: default text" '{"hook_event_name":"Notification"}' "Claude Code needs your attention"
check_message "empty message: default text" '{"message":""}' "Claude Code needs your attention"
check_message "empty stdin: default text" '' "Claude Code needs your attention"
check_message "not JSON: default text" 'not json at all' "Claude Code needs your attention"

echo "notifier"
OUT=$(run '{"message":"x"}')
N=$(field "$OUT" notifier)
case "$N" in
  osascript|windows-toast|notify-send|none) ok "a known notifier: $N" ;;
  *) bad "a known notifier" "got: $N" ;;
esac
[[ "$(field "$OUT" title)" == "$WANT_TITLE" ]] && ok "title is the project notification title" || bad "title is the project notification title" "got: $(field "$OUT" title)"
case "$(uname -s)" in
  Darwin) want=osascript ;;
  MINGW*|MSYS*|CYGWIN*) want=windows-toast ;;
  Linux) if grep -qi microsoft /proc/sys/kernel/osrelease 2>/dev/null; then want=windows-toast; else want=""; fi ;;
  *) want="" ;;
esac
if [[ -z "$want" ]]; then
  ok "notifier on $(uname -s): $N (no fixed expectation here)"
elif [[ "$N" == "$want" ]]; then
  ok "notifier on this machine is $want"
else
  bad "notifier on this machine is $want" "got: $N — is the tool on PATH?"
fi

[[ "$(field "$OUT" toast_duration)" == "long" ]] \
  && ok "Windows toast is a long one (~25 s on screen)" \
  || bad "Windows toast is a long one (~25 s on screen)" "got: $(field "$OUT" toast_duration)"
grep -q 'duration.*\$env:KIT_NOTIFY_DURATION' "$HOOK" && grep -q 'KIT_NOTIFY_DURATION="\$TOAST_DURATION"' "$HOOK" \
  && ok "the toast takes its duration from TOAST_DURATION" \
  || bad "the toast takes its duration from TOAST_DURATION" "KIT_NOTIFY_DURATION is not wired from TOAST_DURATION into the toast code"

echo "notify-send"
if [[ "$(uname -s)" == Linux ]]; then
  FAKE=$(mktemp -d "${TMPDIR:-/tmp}/test-notify.XXXXXX")
  printf '#!/usr/bin/env bash\nprintf "%%s\\n" "$@" > "%s/args"\n' "$FAKE" >"$FAKE/notify-send"
  chmod +x "$FAKE/notify-send"
  printf '%s' '{"message":"-u critical --help"}' \
    | PATH="$FAKE:$(dirname "$(command -v jq)"):/usr/bin:/bin" "$HOOK" >/dev/null 2>&1
  GOT=$(cat "$FAKE/args" 2>/dev/null)
  WANT=$'--\n'"$WANT_TITLE"$'\n-u critical --help'
  [[ "$GOT" == "$WANT" ]] && ok "notify-send gets -- first, so a message starting with - is not a flag" \
    || bad "notify-send gets -- first" "got: $(printf '%s' "$GOT" | tr '\n' '|')"
  rm -rf "$FAKE"
else
  ok "notify-send call: Linux only, skipped on $(uname -s)"
fi

echo "settings.json"
if [[ -f "$SETTINGS" ]] && command -v jq >/dev/null 2>&1; then
  CMD=$(jq -r '.hooks.Notification[0].hooks[0].command // empty' "$SETTINGS")
  TIMEOUT=$(jq -r '.hooks.Notification[0].hooks[0].timeout // empty' "$SETTINGS")
  [[ "$CMD" == ".claude/hooks/notify.sh" ]] && ok "Notification runs .claude/hooks/notify.sh" || bad "Notification runs .claude/hooks/notify.sh" "got: $CMD"
  [[ -n "$TIMEOUT" ]] && ok "Notification hook has a timeout ($TIMEOUT s)" || bad "Notification hook has a timeout"
else
  bad "settings.json readable with jq" "$SETTINGS"
fi

echo
echo "passed: $PASS  failed: $FAIL"
[[ $FAIL -eq 0 ]]
