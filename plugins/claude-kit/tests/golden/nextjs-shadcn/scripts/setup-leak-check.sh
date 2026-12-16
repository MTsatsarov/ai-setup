#!/usr/bin/env bash
# =====================================================
# setup-leak-check.sh — does this text name the AI setup?
# =====================================================
#
#   setup-leak-check.sh [file ...]      reads stdin when no file is given
#   setup-leak-check.sh --pattern       prints the regex (for callers that grep themselves)
#
# Exit 0: clean. Exit 1: the text names the setup — every offending line is
# printed as `<line>: <text>`.
#
# This project keeps its setup private (project.private_setup): readers of the
# repository may see that the team uses AI — co-author trailers are fine — but
# never the setup itself: the .claude/ paths, the skill and command names, the
# agent names, the scripts and hooks, the plan and QA artifacts. Commit
# messages, PR titles and bodies, and review comments are written for those
# readers: what changed and why.
#
# The name lists below are GENERATED from what claude-kit emitted for this
# project, so a new skill or agent is covered the moment it exists. Regenerate
# rather than editing them. protect-plan-artifacts.sh and pr.sh call this.
# =====================================================
set -uo pipefail

PATHS='\.claude/|\.claude-kit/|CLAUDE\.md|SKILL\.md|\.journal\.md|(^|[^[:alnum:]_.-])(docs/plans|docs/qa)(/|[[:space:]]|$)'

SCRIPTS='(^|[^[:alnum:]_.-])(code-rules|list-skills|notify|plan-state|post-compact-reminder|pr|protect-generated-files|protect-migrations|protect-plan-artifacts|qa-env|review-lint|review-plan|setup-leak-check|statusline|test-review-lint|test-review-plan|trace-ticket|verify|verify-stamp|test-[a-z-]+)\.sh'

AGENTS='(^|[^[:alnum:]_-])(backend-developer|backend-tester|frontend-developer|pr-reviewer|qa-web)([^[:alnum:]_-]|$)'

COMMANDS='(^|[[:space:]"'"'"'`(])/(backend-code-quality|backend-entities|backend-migrations|backend-models|backend-module|backend-permissions|backend-tests|create-task|deliver|frontend-api-client|frontend-components|frontend-forms|frontend-pages|implement-plan|list-skills|loop|manual-qa|plan-task|pr|pr-self-check|pr-watch|regenerate-migration|retro|review-pr|self-check|task-question|trace-ticket|verify-change)([^[:alnum:]_/-]|$)'

DOCS='(^|[^[:alnum:]_-])(qa-test-plan|review-pipeline|run-report|safety-invariants|stop-record|task-journal|tracker-drift-check)([^[:alnum:]_-]|$)'

SESSIONS='^[[:space:]]*Claude-Session:|claude\.ai/code/session_'

RE="$PATHS|$SCRIPTS|$AGENTS|$COMMANDS|$DOCS|$SESSIONS"

if [[ "${1:-}" == "--pattern" ]]; then
  printf '%s\n' "$RE"
  exit 0
fi

HITS=$(cat "$@" | grep -nE -- "$RE" | cut -c1-220)

if [[ -n "$HITS" ]]; then
  printf '%s\n' "$HITS"
  exit 1
fi
exit 0
