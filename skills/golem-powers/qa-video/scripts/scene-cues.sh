#!/bin/sh
# scene-cues.sh — visual-change cues for dense-windows.sh (#276).
#
# Suggests windows for cuts and sustained visual change, including silent UI motion.
#
# usage: scene-cues.sh <video> [threshold=0.02]
# Prints t<TAB>t<TAB>scene rows (cues.tsv format) on stdout.
#
# Exit codes: 0 ok, 1 runtime failure, 2 usage error.

set -eu
export LC_ALL=C

[ $# -ge 1 ] && [ $# -le 2 ] || { echo "usage: scene-cues.sh <video> [threshold=0.02]" >&2; exit 2; }
VIDEO="$1"
THRESHOLD="${2:-0.02}"
printf '%s' "$THRESHOLD" | grep -Eq '^[0-9]+([.][0-9]+)?$' \
  || { echo "scene-cues: threshold must be a number: $THRESHOLD" >&2; exit 2; }

command -v ffmpeg >/dev/null 2>&1 || { echo "scene-cues: ffmpeg not found on PATH" >&2; exit 1; }
[ -f "$VIDEO" ] || { echo "scene-cues: video not found: $VIDEO" >&2; exit 1; }

# One scdet pass gives both the cut score and the mean absolute frame
# difference (MAFD, percent). At constant speed the cut score can fall to zero
# while pixels keep changing, so MAFD catches that motion. scdet's score
# times 0.0256, clipped to 1, is select's scene score (to its 3-decimal
# print), so the threshold keeps its meaning; a second select pass would
# double the run time.
# Use integer microsecond PTS, even on long recordings.
# Stream the measurements and publish only the cue rows after a clean decode.
rows="$(
  {
    # FD 3 feeds only measurements and the success marker to the parser.
    # The null muxer can complain even on success, but any other error line
    # (a truncated or damaged file the demuxer reads past, exit 0) fails the
    # scan. Keep the diagnostic tail as complete comment lines since run-step
    # combines stderr and the TSV.
    {
      ffmpeg -v error -nostats -nostdin -xerror -i "$VIDEO" -an \
        -vf "metadata=delete,scdet=100,settb=AVTB,metadata=print:file=-" \
        -f null - 2>&1 >&3 && echo complete >&3
    } | awk '!/^\[(out#|null)/ { print "damaged" > "/dev/fd/3" } { print }' \
      | tail -n 5 | awk '{ gsub(/[[:cntrl:]]/, " "); print "# ffmpeg: " $0 }' >&2
  } 3>&1 | awk -F '[ =:]+' -v threshold="$THRESHOLD" '
    /^frame:/ { t = $4 / 1000000; frames++ }
    /^lavfi.scd.mafd=/ { mafd = $2 + 0; measures++ }
    /^lavfi.scd.score=/ {
      scores++
      if (t < 0) next
      # Accumulate at most one second of changes, so a slow 30 px/s scroll
      # adds up while a blinking cursor or spinner stays far below. Require
      # more than one changed frame, so an isolated sub-threshold edit stays quiet.
      if (t - first > 1) { total = 0; changes = 0 }
      if (mafd > 0) {
        if (!changes) first = t
        changes++
        total += mafd / 100
      }
      # Dense windows already have 1 s pre-roll and 2 s post-roll.
      # Thin motion cues only; a nearby cut still gets its exact PTS.
      score = $2 * 0.0256
      cut = (score > 1 ? 1 : score) > threshold
      motion = mafd > 0 && changes >= 2 && threshold < 1 && total > threshold
      if (cut || (motion && (!emitted || t - last >= 1))) {
        printf "%.3f\t%.3f\tscene\n", t, t
        emitted = 1; last = t
        total = 0; changes = 0
      }
    }
    /^complete$/ { ok = 1 }
    /^damaged$/ { damaged = 1 }
    END { if (!ok || damaged || !frames || frames != scores || frames != measures) exit 1 }
  '
)" || { echo "scene-cues: ffmpeg failed or missing frame measurements: $VIDEO" >&2; exit 1; }

if [ -n "$rows" ]; then
  printf '%s\n' "$rows"
else
  # run-step.sh merges stderr with the TSV. Consumers skip comment lines.
  echo "# scene-cues: no cues detected. Inconclusive: interactions may still have occurred. Check coverage and other evidence." >&2
fi
