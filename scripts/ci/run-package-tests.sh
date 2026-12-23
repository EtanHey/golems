#!/bin/sh
set -eu

set -- bun test --no-env-file ./packages "$@"
if [ "${CI:-}" = true ] || [ "${GITHUB_ACTIONS:-}" = true ] || [ "$(uname -s)" != Darwin ]; then
  exec "$@"
fi

# Match .githooks/pre-push. Only the pinned helper can verify that a
# GOLEMS_HEAVY_SUITE_HELD marker belongs to a live ancestor and reuse its slot.
helper="$HOME/Gits/golems/.worktrees/hooks-live/scripts/hooks/heavy-suite.py"
if [ ! -f "$helper" ] || ! command -v python3 >/dev/null; then
  echo "bun run test: WARNING: python3 or pinned heavy-suite.py missing, running unqueued" >&2
  exec "$@"
fi

# Only the outer push hook should consume Git's ref updates on stdin.
unset GOLEMS_HEAVY_PRE_PUSH
exec python3 "$helper" -- "$@"
