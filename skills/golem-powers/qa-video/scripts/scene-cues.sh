#!/bin/sh
# scene-cues.sh — visual-change cues for dense-windows.sh (#276).
#
# Catches silent clicks and UI changes the narrator never mentions.
#
# usage: scene-cues.sh <video> [threshold=0.02]
# Prints t<TAB>t<TAB>scene rows (cues.tsv format) on stdout.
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

# A steady pan can have almost constant frame differences, so the scene
# score falls to zero. Keep every frame's score and scdet's mean absolute
# frame difference (percent of full scale). Check ffmpeg before parsing.
log="$(ffmpeg -v error -nostdin -i "$VIDEO" -an \
  -vf "select='gte(scene,0)',scdet,metadata=print:file=-" -f null -)" \
  || { echo "scene-cues: ffmpeg failed on $VIDEO" >&2; exit 1; }

printf '%s\n' "$log" | awk -F= -v threshold="$THRESHOLD" '
  function cue() {
    # Require two moving frames above a small noise floor. One motion cue
    # per second keeps overlapping dense windows without one row per frame.
    moving = (delta >= 0.25)
    if (t >= 0 && (score > threshold || (moving && previous && (!seen || t-last >= 1)))) {
      printf "%.3f\t%.3f\tscene\n", t, t
      last = t
      seen = 1
    }
    previous = moving
  }
  /^frame:/ {
    if (started) cue()
    started = 1
    sub(/^.*pts_time:/, "")
    t = $0 + 0
    score = delta = 0
  }
  $1 == "lavfi.scene_score" { score = $2 + 0 }
  $1 == "lavfi.scd.mafd" { delta = $2 + 0 }
  END {
    if (started) cue()
    # run-step merges stderr into the log. Dense windows skips comments.
    if (!seen) print "# no cues detected (not evidence of no interaction)" > "/dev/stderr"
  }'
