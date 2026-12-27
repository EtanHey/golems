#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# The whole receipt (batch table, hook install, live rows) runs in one slot of the heavy line.
if [ -f "$HERE/../hooks/in-line.sh" ]; then
  source "$HERE/../hooks/in-line.sh"
  take_line live-receipt "$HERE/post-merge-live.sh" "$@"
fi
exec node "$HERE/post-merge-live.mjs" "$@"
