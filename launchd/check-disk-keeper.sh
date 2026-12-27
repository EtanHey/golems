#!/bin/bash
# The checkout renders the plist, but the scheduled job runs the installed copy.
set -euo pipefail
keeper="$HOME/.golems/current/scripts/fleet/disk-keeper.py"
if [[ ! -f "$keeper" ]] || ! seconds=$(python3 -B "$keeper" --interval-seconds) || [[ ! $seconds =~ ^[1-9][0-9]*$ ]]; then
    echo "ERROR: install a release with a working disk keeper first ($keeper)" >&2
    exit 1
fi
