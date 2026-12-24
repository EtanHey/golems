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
# times 0.0256, clipped to 1, is select's scene score; a second select pass
# would double the run time.
# scdet prints 3 decimals, so a printed 0 can hide a score up to 0.0000128.
# Below that threshold select picks the frames itself, at full precision.
# Use integer microsecond PTS, even on long recordings.
# Stream the measurements and publish only the cue rows after a clean decode.
PICK=""
if awk -v threshold="$THRESHOLD" 'BEGIN { exit !(threshold < 0.0000128) }'; then
  PICK="select=gt(scene\\,$THRESHOLD),"
fi
rows="$(
  {
    # FD 3 feeds only measurements and the success markers to the parser.
    # repeat+error prints every line with its own prefix. Output-side lines
    # (null muxer, output stream) can appear on healthy files; any other
    # line, such as a truncated or damaged file the demuxer reads past with
    # exit 0, fails the scan. The check reports "clean" only when it saw
    # none, so a lost report fails closed. Keep the diagnostic tail as
    # complete comment lines since run-step combines stderr and the TSV.
    {
      ffmpeg -v repeat+error -nostats -nostdin -xerror -i "$VIDEO" -an \
        -vf "metadata=delete,${PICK}scdet=100,settb=AVTB,metadata=print:file=-" \
        -f null - 2>&1 >&3 && echo complete >&3
    } | awk '!/^\[(out#|null|vost#)/ { bad = 1 } { print }
             END { if (!bad) print "clean" > "/dev/fd/3" }' \
      | tail -n 5 | awk '{ gsub(/[[:cntrl:]]/, " "); print "# ffmpeg: " $0 }' >&2
  } 3>&1 | awk -F '[ =:]+' -v threshold="$THRESHOLD" -v picked="$PICK" '
    /^frame:/ { t = $4 / 1000000; frames++ }
    /^lavfi.scd.mafd=/ { mafd = $2 + 0; measures++ }
    /^lavfi.scd.score=/ {
      scores++
      if (t < 0) next
      # Keep the changed frames of the last second (a rolling second), so a
      # slow 30 px/s scroll adds up while a blinking cursor or spinner stays
      # far below. Motion takes at least two changed frames: a lone one is a
      # cut or nothing.
      if (mafd > 0) { at[tail] = t; diff[tail] = mafd / 100; total += diff[tail]; tail++ }
      while (head < tail && t - at[head] > 1) {
        total -= diff[head]; delete at[head]; delete diff[head]; head++
      }
      if (head == tail) total = 0
      # Dense windows already have 1 s pre-roll and 2 s post-roll.
      # Thin motion cues only; a nearby cut still gets its exact PTS.
      # scdet prints its score to 3 decimals, so compare the highest score
      # that prints as this one: a cut up to 0.00003 below the threshold may
      # be listed, and none above it is missed. A printed 0 is a cut only
      # when select picked the frame.
      score = ($2 + 0.0005) * 0.0256
      cut = picked != "" || ($2 > 0 && (score > 1 ? 1 : score) > threshold)
      motion = mafd > 0 && tail - head >= 2 && threshold < 1 && total > threshold
      if (cut || (motion && (!emitted || t - last >= 1))) {
        printf "%.3f\t%.3f\tscene\n", t, t
        emitted = 1; last = t
        while (head < tail) { delete at[head]; delete diff[head]; head++ }
        total = 0
      }
    }
    /^complete$/ { ok = 1 }
    /^clean$/ { clean = 1 }
    END { if (!ok || !clean || (!frames && picked == "") || frames != scores || frames != measures) exit 1 }
  '
)" || { echo "scene-cues: ffmpeg failed or missing frame measurements: $VIDEO" >&2; exit 1; }

if [ -n "$rows" ]; then
  printf '%s\n' "$rows"
else
  # run-step.sh merges stderr with the TSV. Consumers skip comment lines.
  echo "# scene-cues: no cues detected. Inconclusive: interactions may still have occurred. Check coverage and other evidence." >&2
fi
