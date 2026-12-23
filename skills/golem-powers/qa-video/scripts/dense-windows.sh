#!/bin/sh
# dense-windows.sh — dense-frame contact sheets around QA action cues (#276).
#
# A click's target, hover state and resulting animation all happen in under a
# second, so interval/hotspot frames cannot show them. This extracts every
# window around a cue at 1-120 fps and tiles the frames into 5x4 contact sheets.
#
# usage: dense-windows.sh <video> <cues.tsv> <outdir> [fps=10] [pre=1.0] [post=2.0]
#
#   cues.tsv   rows of start_s<TAB>end_s<TAB>label (blank and # lines skipped)
#   outdir     gets sheet_NNN.jpg plus index.tsv:
#              sheet_file<TAB>window_start_s<TAB>fps<TAB>tiles<TAB>label
#              and frames.tsv, one row per tile:
#              sheet_file<TAB>tile<TAB>t_s + appended provenance columns
#              (see references/provenance.md); registered full-size frames are durable inspection targets.
#              Times are the real presentation timestamps of the extracted
#              frames (ffmpeg showinfo), not the requested window start: input
#              seeking can leave the first output frame later than the window
#              start (low or variable frame rate sources). window_start_s is
#              the time of the sheet's first tile, and tile i (row-major,
#              0-based) is at window_start_s + i/fps; frames.tsv is exact.
#              A window with more than 20 frames spills onto further sheets.
#
# No drawtext: common ffmpeg builds lack freetype. Timestamps live in the index.
# DENSE_TILE_WIDTH sets the tile width in px (default and minimum 480).
#
# Exit codes: 0 ok, 1 runtime failure, 2 usage error.

set -eu

TAB="$(printf '\t')"
COLS=5
ROWS=4
PER_SHEET=$((COLS * ROWS))

usage() {
  echo "usage: dense-windows.sh <video> <cues.tsv> <outdir> [fps=10] [pre=1.0] [post=2.0] [--keep-frames] (fps: integer 1-120)" >&2
  exit 2
}
die() { echo "dense-windows: $*" >&2; exit 1; }
is_num() { printf '%s' "$1" | grep -Eq '^[0-9]+([.][0-9]+)?$'; }

KEEP_FRAMES="${DENSE_KEEP_FRAMES:-0}"
# Rotate the original arguments, removing the optional flag without losing spaces.
for arg do
  shift
  case "$arg" in --keep-frames) KEEP_FRAMES=1 ;; *) set -- "$@" "$arg" ;; esac
done
[ $# -ge 3 ] && [ $# -le 6 ] || usage
VIDEO="$1"; CUES="$2"; OUTDIR="$3"
FPS="${4:-10}"; PRE="${5:-1.0}"; POST="${6:-2.0}"

printf '%s' "$FPS" | grep -Eq '^[0-9]+$' || { echo "dense-windows: fps must be an integer 1-120: $FPS" >&2; exit 2; }
[ "$FPS" -ge 1 ] && [ "$FPS" -le 120 ] || { echo "dense-windows: fps must be 1-120: $FPS" >&2; exit 2; }
is_num "$PRE" || { echo "dense-windows: pre must be seconds >= 0: $PRE" >&2; exit 2; }
is_num "$POST" || { echo "dense-windows: post must be seconds >= 0: $POST" >&2; exit 2; }

FRAME_FORMAT="${DENSE_FRAME_FORMAT:-jpg}"
case "$FRAME_FORMAT" in jpg|png) ;; *) die "DENSE_FRAME_FORMAT must be jpg or png" ;; esac
MAX_GB="${DENSE_MAX_GB:-5}"
is_num "$MAX_GB" || die "DENSE_MAX_GB must be GB >= 0: $MAX_GB"
MAX_KIB="$(awk -v g="$MAX_GB" 'BEGIN { printf "%.6f", g * 1024 * 1024 }')"
KEEP_LIST="${DENSE_KEEP_LIST:-}"
[ -z "$KEEP_LIST" ] || [ -f "$KEEP_LIST" ] || die "DENSE_KEEP_LIST not found: $KEEP_LIST"

TILE_W="${DENSE_TILE_WIDTH:-480}"
printf '%s' "$TILE_W" | grep -Eq '^[0-9]+$' || die "DENSE_TILE_WIDTH must be an integer: $TILE_W"
[ "$TILE_W" -ge 480 ] || TILE_W=480

command -v ffmpeg >/dev/null 2>&1 || die "ffmpeg not found on PATH"
[ -f "$VIDEO" ] || die "video not found: $VIDEO"
[ -f "$CUES" ] || die "cues file not found: $CUES"
SCRIPTS="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
python3 "$SCRIPTS/must-read.py" guard "$CUES" "$OUTDIR" "$FPS" "$PRE" "$POST" || exit 2

# Duration from ffmpeg's own header (ffprobe is not guaranteed alongside it).
DURATION="$(ffmpeg -hide_banner -i "$VIDEO" 2>&1 \
  | sed -n 's/.*Duration: \([0-9]*\):\([0-9]*\):\([0-9.]*\).*/\1 \2 \3/p' \
  | awk 'NR == 1 { printf "%.3f", $1 * 3600 + $2 * 60 + $3 }')"
[ -n "$DURATION" ] || die "cannot read duration (not a video?): $VIDEO"

SCRIPTS="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
SOURCE_FPS="$(bash "$SCRIPTS/source-fps.sh" "$VIDEO")" || die "cannot probe source fps"
awk -v n="$FPS" -v m="$SOURCE_FPS" 'BEGIN { exit !(n>m) }' &&
  echo "WARN: requested $FPS fps exceeds source $SOURCE_FPS fps; frames will repeat" >&2
[ ! -e "$OUTDIR/frames.tsv" ] || die "use a fresh output directory"
case "$(basename "$OUTDIR")" in refine*) DEFAULT_SOURCE=refine ;; *) DEFAULT_SOURCE=dense ;; esac
SOURCE="${QA_FRAME_SOURCE:-$DEFAULT_SOURCE}"
case "$SOURCE" in dense|refine) ;; *) die "QA_FRAME_SOURCE must be dense or refine" ;; esac
mkdir -p "$OUTDIR"
# The trap owns only the active window, never another job's output.
FRAME_PREFIX=""
SLOT=""
cleanup_failed_window() {
  rc=$?
  trap - EXIT
  if [ -n "$FRAME_PREFIX" ]; then
    if [ "$KEEP_FRAMES" != 1 ]; then
      python3 "$SCRIPTS/provenance.py" cleanup "$OUTDIR" "$FRAME_PREFIX" "$KEEP_LIST" || rc=1
    fi
  fi
  # Rename first (atomic), so the slot never sits pid-less under its shared name
  # where a waiter could reclaim it and then lose its own new slot to our rmdir.
  if [ -n "$SLOT" ] && mv "$SLOT" "$SLOT.release.$$" 2>/dev/null; then
    rm -f "$SLOT.release.$$/pid"; rmdir "$SLOT.release.$$" || rc=1
  fi
  exit "$rc"
}
trap cleanup_failed_window EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
SLOTS="${DENSE_SLOTS:-2}"
printf '%s' "$SLOTS" | grep -Eq '^[0-9]+$' || die "DENSE_SLOTS must be an integer >= 0"
if [ "$SLOTS" -gt 0 ]; then
  FREE_GB="${DENSE_SLOT_FREE_GB:-100}"; is_num "$FREE_GB" || die "DENSE_SLOT_FREE_GB must be GB >= 0"
  FREE_KIB="$(df -Pk "$OUTDIR" | awk 'END {print $4}')"
  is_num "$FREE_KIB" || die "cannot measure free space on $OUTDIR"
  if awk -v k="$FREE_KIB" -v g="$FREE_GB" 'BEGIN {exit !(k < g*1024*1024)}'; then
    LOCK_ROOT="${DENSE_LOCK_DIR:-${HOME:?HOME is required}/.cache/golems/dense-slots}"
    mkdir -p "$LOCK_ROOT"
    WAIT_S="${DENSE_SLOT_WAIT_S:-3600}"
    printf '%s' "$WAIT_S" | grep -Eq '^[0-9]+$' || die "DENSE_SLOT_WAIT_S must be an integer >= 0"
    deadline=$(( $(date +%s) + WAIT_S )); delay=1
    aged() {
      modified=$(stat -f %m "$1" 2>/dev/null) || modified=$(stat -c %Y "$1" 2>/dev/null) || return 1
      [ "$(( $(date +%s) - modified ))" -ge 60 ]
    }
    while [ -z "$SLOT" ]; do
      n=1
      while [ "$n" -le "$SLOTS" ]; do
        candidate="$LOCK_ROOT/slot-$n"
        if mkdir "$candidate" 2>/dev/null; then
          SLOT="$candidate"; printf '%s\n' "$$" > "$SLOT/pid"; break
        fi
        reclaim="$LOCK_ROOT/reclaim-$n"
        if aged "$reclaim"; then rmdir "$reclaim" 2>/dev/null || :; fi
        if mkdir "$reclaim" 2>/dev/null; then
          pid="$(cat "$candidate/pid" 2>/dev/null || :)"; stale=false
          case "$pid" in
            '') aged "$candidate" && stale=true ;;
            0|*[!0-9]*) aged "$candidate" && stale=true ;;
            *) kill -0 "$pid" 2>/dev/null || stale=true ;;
          esac
          if [ "$stale" = true ]; then
            rm -f "$candidate/pid"
            if rmdir "$candidate" 2>/dev/null; then rmdir "$reclaim"; continue; fi
          fi
          rmdir "$reclaim"
        fi
        n=$((n + 1))
      done
      [ -z "$SLOT" ] || break
      remaining=$((deadline - $(date +%s)))
      if [ "$remaining" -le 0 ]; then
        echo "dense-windows: waiting for dense slot ($SLOTS slots; deadline reached)" >&2
        die "DENSE_SLOT_WAIT_TIMEOUT wait_s=$WAIT_S lock_root=$LOCK_ROOT"
      fi
      [ "$delay" -le "$remaining" ] || delay=$remaining
      echo "dense-windows: waiting for dense slot ($SLOTS slots; retry in ${delay}s)" >&2
      sleep "$delay"
      [ "$delay" -ge 4 ] || delay=$((delay * 2))
    done
  fi
fi
WINDOWS="$OUTDIR/.windows.tsv"
# Pad each cue to [start-pre, end+post], clamp to the video, sort, and merge
# overlapping windows. Output: start<TAB>end<TAB>label (labels joined " | ").
awk -F'\t' -v pre="$PRE" -v post="$POST" -v dur="$DURATION" '
  /^[[:space:]]*(#|$)/ { next }
  $1 !~ /^[0-9]+([.][0-9]+)?$/ || $2 !~ /^[0-9]+([.][0-9]+)?$/ {
    printf "dense-windows: bad cue row %d: %s\n", NR, $0 > "/dev/stderr"; bad = 1; next
  }
  {
    s = $1 - pre; if (s < 0) s = 0
    e = $2 + post; if (e > dur) e = dur
    if (e <= s) next
    label = $3; gsub(/[\t\r\n]/, " ", label)
    printf "%.3f\t%.3f\t%s\n", s, e, label
  }
  END { exit bad }
' "$CUES" > "$WINDOWS.raw" || die "invalid cues file: $CUES"

sort -t "$TAB" -k1,1n -k2,2n "$WINDOWS.raw" | awk -F'\t' '
  function flush() { if (have) printf "%.3f\t%.3f\t%s\n", ws, we, wl }
  {
    if (have && $1 <= we) {
      if ($2 > we) we = $2
      if ($3 != "" && index(" | " wl " | ", " | " $3 " | ") == 0) wl = (wl == "" ? $3 : wl " | " $3)
      next
    }
    flush(); have = 1; ws = $1; we = $2; wl = $3
  }
  END { flush() }
' > "$WINDOWS"

[ -s "$WINDOWS" ] || die "no usable cues in $CUES. This does not prove nothing happened."

INDEX="$OUTDIR/index.tsv"
FRAMES="$OUTDIR/frames.tsv"
: > "$INDEX.tmp"
: > "$FRAMES"
window_no=0
sheet_no=0

while IFS="$TAB" read -r ws we label; do
  frames="$(awk -v s="$ws" -v e="$we" -v f="$FPS" 'BEGIN { printf "%d", (e - s) * f + 0.5 }')"
  [ "$frames" -gt 0 ] || continue

  disk_usage="$(du -sk "$OUTDIR")" || die "DENSE_BUDGET_MEASURE_FAILED outdir=$OUTDIR"
  used_kib="$(printf '%s\n' "$disk_usage" | awk '{print $1}')"
  awk -v used="$used_kib" -v max="$MAX_KIB" 'BEGIN { exit !(used > max) }' &&
    die "DENSE_BUDGET_EXCEEDED used_kib=$used_kib max_kib=$MAX_KIB max_gb=$MAX_GB outdir=$OUTDIR"
  window_no=$((window_no + 1))
  # Refuse collisions before assigning trap ownership.
  [ -z "$(find "$OUTDIR" -maxdepth 1 -name "window_$window_no-f_*")" ] || die "frame prefix already exists"
  FRAME_PREFIX="$OUTDIR/window_$window_no"
  # showinfo logs each output frame's pts_time, relative to the seek point.
  # AIDEV-NOTE: never index from $ws + i/fps alone; the first frame's PTS can
  # be > 0 after input seeking (#279 review), shifting every tile's time.
  # AIDEV-NOTE: -fps_mode passthrough keeps PNGs and showinfo rows one-to-one.
  # This applies to JPEG intermediates too.
  # The image2 muxer's default cfr sync pads the gap before a late first frame
  # with duplicates emitted after showinfo (VFR recordings with an audio track),
  # so PNG n would no longer be showinfo row n. The fps filter already makes
  # the stream constant-rate; the muxer must not add or drop frames.
  ffmpeg -hide_banner -loglevel info -nostdin -ss "$ws" -i "$VIDEO" -t "$(awk -v s="$ws" -v e="$we" 'BEGIN { printf "%.3f", e - s }')" \
    -vf "fps=$FPS,showinfo" -fps_mode passthrough -frames:v "$frames" -q:v 3 "$FRAME_PREFIX-f_%05d.$FRAME_FORMAT" \
    2> "$FRAME_PREFIX-showinfo.log" \
    || { tail -5 "$FRAME_PREFIX-showinfo.log" >&2; die "frame extraction failed for window $ws-$we"; }

  got="$(find "$OUTDIR" -maxdepth 1 -name "window_$window_no-f_*.$FRAME_FORMAT" | wc -l | tr -d ' ')"
  [ "$got" -gt 0 ] || die "no frames extracted for window $ws-$we"

  # Absolute time of each extracted frame, one per line, in output order.
  sed -n 's/.*Parsed_showinfo.* n: *[0-9]* .*pts_time:\([-0-9.e+]*\).*/\1/p' "$FRAME_PREFIX-showinfo.log" \
    | head -n "$got" | awk -v s="$ws" '{ printf "%.3f\n", s + $1 }' > "$FRAME_PREFIX-pts.txt"
  [ "$(wc -l < "$FRAME_PREFIX-pts.txt" | tr -d ' ')" -eq "$got" ] \
    || die "cannot read frame timestamps for window $ws-$we"

  chunk=0
  while [ $((chunk * PER_SHEET)) -lt "$got" ]; do
    first=$((chunk * PER_SHEET))
    tiles=$((got - first)); [ "$tiles" -le "$PER_SHEET" ] || tiles=$PER_SHEET
    sheet_no=$((sheet_no + 1))
    sheet="$(printf 'sheet_%03d.jpg' "$sheet_no")"
    ffmpeg -hide_banner -loglevel error -nostdin -y -start_number $((first + 1)) \
      -i "$FRAME_PREFIX-f_%05d.$FRAME_FORMAT" -frames:v 1 -vf "scale=$TILE_W:-2,tile=${COLS}x${ROWS}" -q:v 3 "$OUTDIR/$sheet" \
      || die "tiling failed for $sheet"
    start="$(sed -n "$((first + 1))p" "$FRAME_PREFIX-pts.txt")"
    printf '%s\t%s\t%s\t%s\t%s\n' "$sheet" "$start" "$FPS" "$tiles" "$label" >> "$INDEX.tmp"
    python3 "$SCRIPTS/provenance.py" sheet "$OUTDIR" "$FRAME_PREFIX" "$SOURCE" "$sheet" "$first" "$tiles"
    chunk=$((chunk + 1))
  done
  if [ "$KEEP_FRAMES" != 1 ]; then
    python3 "$SCRIPTS/provenance.py" cleanup "$OUTDIR" "$FRAME_PREFIX" "$KEEP_LIST"
  fi
  FRAME_PREFIX=""
done < "$WINDOWS"

mv "$INDEX.tmp" "$INDEX"
echo "dense-windows: $sheet_no sheet(s) -> $INDEX"
