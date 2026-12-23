#!/bin/sh
set -eu

set -- bun test --no-env-file ./packages "$@"
system=$(uname -s)
if [ "$system" != Darwin ]; then
    exec "$@"
fi

helper="$HOME/Gits/golems/.worktrees/hooks-live/scripts/hooks/heavy-suite.py"
if [ ! -f "$helper" ] || ! command -v python3 >/dev/null; then
    echo "heavy-suite: macOS package tests require python3 and the pinned hooks-live heavy-suite.py" >&2
    exit 75
fi

# Only the outer hook consumes Git updates. Let the helper verify any inherited slot.
unset GOLEMS_HEAVY_PRE_PUSH
exec python3 "$helper" -- "$@"
