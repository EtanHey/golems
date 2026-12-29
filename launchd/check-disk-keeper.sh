#!/bin/bash
# The checkout renders the plist, but the scheduled job runs the installed copy.
set -euo pipefail
scripts="$HOME/.golems/current/scripts"
keeper="$scripts/fleet/disk-keeper.py"
if [[ ! -f "$keeper" ]] || ! seconds=$(python3 -B "$keeper" --interval-seconds) || [[ ! $seconds =~ ^[1-9][0-9]*$ ]]; then
    echo "ERROR: install a release with a working disk keeper first ($keeper)" >&2
    exit 1
fi
# The interval query returns before the keeper invokes either Python helper.
for helper in guarded-remove lib/worktree-gc-state.py; do
    if [[ ! -f "$scripts/$helper" || ! -r "$scripts/$helper" || ! -s "$scripts/$helper" ]]; then
        echo "ERROR: install a release with a working disk keeper first (missing or unreadable $scripts/$helper)" >&2
        exit 1
    fi
done
