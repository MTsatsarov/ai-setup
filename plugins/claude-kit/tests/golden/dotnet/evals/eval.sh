#!/usr/bin/env bash
# =====================================================
# eval.sh — compare two versions of a skill on the same frozen cases
# =====================================================
#
#   .claude/evals/eval.sh run --a <spec> --b <spec> --cases 42,57 [--runs 3] [-j 2]
#   .claude/evals/eval.sh run --suite ship --cases PROJ-123 [--a historical[:stage2]] [--b local] [--dry-run]
#   .claude/evals/eval.sh snapshot 42,57 | snapshot --suite ship PROJ-123
#   .claude/evals/eval.sh resume|judge|report <run-dir>
#   .claude/evals/eval.sh list | clean
#
#   spec   local            this checkout's .claude/ as it is now, uncommitted edits included
#          dir:<path>       any folder holding a .claude setup
#          ref:<ref>        this repo's .claude/ at a branch, tag or commit
#          pr:<N>           this repo's PR #N merged into its base — the setup once it merges
#          kit:<path>       .claude/ re-rendered from .claude-kit/answers.json with
#                           another claude-kit checkout (its plugins/claude-kit folder)
#
# See .claude/evals/README.md.
# =====================================================
set -euo pipefail
exec python3 "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/eval.py" "$@"
