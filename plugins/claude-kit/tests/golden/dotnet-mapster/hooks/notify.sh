#!/usr/bin/env bash
# =====================================================
# notify.sh — Notification hook: a desktop notification when Claude Code needs
# your attention (a permission prompt, or waiting for your input).
# =====================================================
#
# One script for every machine the setup runs on:
#   macOS                       osascript
#   Windows, from WSL or        a Windows toast through powershell.exe
#   from Git Bash
#   Linux                       notify-send, when it is installed
# Anything else, or a missing tool: nothing is shown. A notification is a
# convenience, so this hook never fails and never prints; settings.json gives it
# a timeout so a stuck notifier cannot hold anything up.
#
# The text comes from the hook's JSON (.message) and reaches each notifier as
# data — an argument for osascript and notify-send, environment variables for
# PowerShell — never spliced into code. The PowerShell code is one static line
# without double quotes, so it survives the Windows command line from both WSL
# and Git Bash; from WSL its variables cross over through WSLENV. notify-send
# gets `--` first, so a message starting with `-` is not read as a flag.
#
# The Windows toast is shown under Windows PowerShell's app id, which every
# Windows 10/11 has registered — no module to install. It is a long toast
# (TOAST_DURATION, ~25 s on screen): the default ~5 s pop-up was gone before
# anyone looked, and the hook fires exactly when you are looking somewhere else.
#
# KIT_NOTIFY_DRY_RUN=1 prints the chosen notifier, the toast duration and the
# text instead of showing anything (used by test-notify.sh). The message is
# printed last, so a multi-line one stays whole.
# Bash 3.2 compatible (macOS).
# =====================================================

TITLE='Mapster'\''s shop $(x)'
DEFAULT_MSG="Claude Code needs your attention"
TOAST_DURATION="long"

INPUT="$(cat 2>/dev/null || true)"
MSG=""
if command -v jq >/dev/null 2>&1; then
  MSG="$(printf '%s' "$INPUT" | jq -r '.message // empty' 2>/dev/null || true)"
fi
[ -n "$MSG" ] || MSG="$DEFAULT_MSG"

notifier() {
  case "$(uname -s)" in
    Darwin)
      command -v osascript >/dev/null 2>&1 && echo osascript ;;
    MINGW*|MSYS*|CYGWIN*)
      command -v powershell.exe >/dev/null 2>&1 && echo windows-toast ;;
    Linux)
      if grep -qi microsoft /proc/sys/kernel/osrelease 2>/dev/null && command -v powershell.exe >/dev/null 2>&1; then
        echo windows-toast
      elif command -v notify-send >/dev/null 2>&1; then
        echo notify-send
      fi ;;
  esac
}

NOTIFIER="$(notifier)"

if [ "${KIT_NOTIFY_DRY_RUN:-0}" = "1" ]; then
  printf 'notifier=%s\ntitle=%s\ntoast_duration=%s\nmessage=%s\n' "${NOTIFIER:-none}" "$TITLE" "$TOAST_DURATION" "$MSG"
  exit 0
fi

TOAST='[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]; $x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02); $x.DocumentElement.SetAttribute('"'"'duration'"'"', $env:KIT_NOTIFY_DURATION);$t = $x.GetElementsByTagName('"'"'text'"'"'); [void]$t.Item(0).AppendChild($x.CreateTextNode($env:KIT_NOTIFY_TITLE)); [void]$t.Item(1).AppendChild($x.CreateTextNode($env:KIT_NOTIFY_MSG)); [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('"'"'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'"'"').Show([Windows.UI.Notifications.ToastNotification]::new($x))'

case "$NOTIFIER" in
  osascript)
    osascript -e 'on run argv' -e 'display notification (item 2 of argv) with title (item 1 of argv)' -e 'end run' \
      "$TITLE" "$MSG" >/dev/null 2>&1 ;;
  windows-toast)
    KIT_NOTIFY_TITLE="$TITLE" KIT_NOTIFY_MSG="$MSG" KIT_NOTIFY_DURATION="$TOAST_DURATION" \
    WSLENV="KIT_NOTIFY_TITLE:KIT_NOTIFY_MSG:KIT_NOTIFY_DURATION${WSLENV:+:$WSLENV}" MSYS_NO_PATHCONV=1 \
      powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -Command "$TOAST" </dev/null >/dev/null 2>&1 ;;
  notify-send)
    notify-send -- "$TITLE" "$MSG" >/dev/null 2>&1 ;;
esac

exit 0
