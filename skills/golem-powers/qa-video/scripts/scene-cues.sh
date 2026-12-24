#!/bin/sh
# scene-cues.sh — visual-change cues for dense-windows.sh (#276).
#
# Point cues for cuts, intervals for sustained visual changes.
#
# usage: scene-cues.sh <video> [threshold=0.02]
# Prints start<TAB>end<TAB>scene rows on stdout. Empty result: comment on stderr.
#
# Exit codes: 0 ok, 1 runtime failure, 2 usage error.

set -eu

[ $# -ge 1 ] && [ $# -le 2 ] || { echo "usage: scene-cues.sh <video> [threshold=0.02]" >&2; exit 2; }
VIDEO="$1"
THRESHOLD="${2:-0.02}"
printf '%s' "$THRESHOLD" | grep -Eq '^[0-9]+([.][0-9]+)?$' \
  || { echo "scene-cues: threshold must be a number: $THRESHOLD" >&2; exit 2; }

command -v ffmpeg >/dev/null 2>&1 || { echo "scene-cues: ffmpeg not found on PATH" >&2; exit 1; }
[ -f "$VIDEO" ] || { echo "scene-cues: video not found: $VIDEO" >&2; exit 1; }

SCRIPTS="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
exec python3 "$SCRIPTS/scene-cues.py" "$VIDEO" "$THRESHOLD"
