#!/usr/bin/env bats
# qa-video dense action windows (#276): dense-windows.sh merges cue windows,
# tiles 5x4 contact sheets and indexes every tile to a timestamp.

setup() {
  REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
  SCRIPTS="$REPO_ROOT/skills/golem-powers/qa-video/scripts"
  DENSE="$SCRIPTS/dense-windows.sh"
  SCENE="$SCRIPTS/scene-cues.sh"
  WORK="$BATS_TEST_TMPDIR/work"
  mkdir -p "$WORK"
  VIDEO="$WORK/synthetic.mp4"
  ffmpeg -hide_banner -loglevel error -f lavfi -i testsrc=size=640x360:rate=30 \
    -t 6 -pix_fmt yuv420p "$VIDEO"

  # Two overlapping cues and one separate cue. With pre=0.5 post=0.5:
  #   [0.0,2.0] + [1.3,3.0] -> [0.0,3.0] (30 frames at 10 fps -> 2 sheets)
  #   [4.0,5.3]                          (13 frames at 10 fps -> 1 sheet)
  CUES="$WORK/cues.tsv"
  printf '0.5\t1.5\tclick save\n1.8\t2.5\thover menu\n4.5\t4.8\tscene\n' > "$CUES"
}

@test "dense-windows: overlapping cues merge into 2 windows with correct sheets and index" {
  run "$DENSE" "$VIDEO" "$CUES" "$WORK/out" 10 0.5 0.5
  [ "$status" -eq 0 ] || { printf '%s\n' "$output"; return 1; }

  index="$WORK/out/index.tsv"
  [ -f "$index" ]

  # 3 sheets: window 1 spills to a second sheet, window 2 fits on one.
  [ "$(wc -l < "$index" | tr -d ' ')" -eq 3 ]
  [ "$(find "$WORK/out" -maxdepth 1 -name 'sheet_*.jpg' | wc -l | tr -d ' ')" -eq 3 ]

  # Exactly 2 distinct windows after the merge.
  [ "$(cut -f5 "$index" | sort -u | wc -l | tr -d ' ')" -eq 2 ]

  expected="$(printf '%s\n' \
    "sheet_001.jpg	0.000	10	20	click save | hover menu" \
    "sheet_002.jpg	2.000	10	10	click save | hover menu" \
    "sheet_003.jpg	4.000	10	13	scene")"
  [ "$(cat "$index")" = "$expected" ] || {
    printf 'got:\n%s\nwant:\n%s\n' "$(cat "$index")" "$expected"
    return 1
  }

  # Every indexed sheet exists and is a 5x4 grid of 480 px tiles.
  while IFS="$(printf '\t')" read -r sheet _start _fps _tiles _label; do
    [ -s "$WORK/out/$sheet" ]
    width="$(ffmpeg -hide_banner -i "$WORK/out/$sheet" 2>&1 \
      | sed -n 's/.*Video:.*[^0-9]\([0-9][0-9]*\)x\([0-9][0-9]*\).*/\1/p' | head -1)"
    [ "$width" -eq 2400 ]
  done < "$index"

  # Keep output flat for existing callers; full-size frames/logs remain files.
  [ -z "$(find "$WORK/out" -mindepth 1 -type d)" ]
}

@test "dense-windows: tile i of a sheet is at window_start + i/fps" {
  run "$DENSE" "$VIDEO" "$CUES" "$WORK/out" 10 0.5 0.5
  [ "$status" -eq 0 ]

  # Sheet 2, tile 7 -> 2.0 + 7/10 = 2.7 s.
  ts="$(awk -F'\t' '$1 == "sheet_002.jpg" { printf "%.3f", $2 + 7 / $3 }' "$WORK/out/index.tsv")"
  [ "$ts" = "2.700" ]
}

@test "dense-windows: default fps is 10" {
  printf '2.0\t2.5\tclick\n' > "$WORK/one.tsv"
  run "$DENSE" "$VIDEO" "$WORK/one.tsv" "$WORK/out"
  [ "$status" -eq 0 ]
  # default pre=1.0 post=2.0 -> [1.0,4.5] = 35 frames -> 20 + 15.
  [ "$(cut -f2-4 "$WORK/out/index.tsv")" = "$(printf '1.000\t10\t20\n3.000\t10\t15')" ]
}

@test "dense-windows: fails cleanly on a missing video" {
  run "$DENSE" "$WORK/nope.mp4" "$CUES" "$WORK/out"
  [ "$status" -eq 1 ]
  [[ "$output" == *"video not found"* ]] || false
  [ ! -e "$WORK/out/index.tsv" ]
}

@test "dense-windows: rejects fps outside integer 1-120" {
  for fps in 0 -1 121 1.5 invalid; do
    run "$DENSE" "$VIDEO" "$CUES" "$WORK/out" "$fps"
    [ "$status" -eq 2 ]
    [[ "$output" == *"1-120"* ]] || false
    [ ! -e "$WORK/out/index.tsv" ]
  done
}

@test "dense-windows: accepts both 1 and 120 fps bounds" {
  printf '1\t2\tclick\n' > "$WORK/one.tsv"
  for fps in 1 120; do
    run "$DENSE" "$VIDEO" "$WORK/one.tsv" "$WORK/out-$fps" "$fps" 0 0
    [ "$status" -eq 0 ] || { printf '%s\n' "$output"; return 1; }
    [ "$(wc -l < "$WORK/out-$fps/frames.tsv" | tr -d ' ')" -eq "$fps" ]
  done
}

@test "dense-windows: warns above source fps and still extracts" {
  printf '1\t2\tclick\n' > "$WORK/one.tsv"
  run "$DENSE" "$VIDEO" "$WORK/one.tsv" "$WORK/out" 50 0 0
  [ "$status" -eq 0 ] || { printf '%s\n' "$output"; return 1; }
  [[ "$output" == *"WARN: requested 50 fps exceeds source 30.000 fps; frames will repeat"* ]] || false
  [ "$(wc -l < "$WORK/out/frames.tsv" | tr -d ' ')" -eq 50 ]
  [ "$(awk -F'\t' '$9 != "" { n++ } END { print n+0 }' "$WORK/out/frames.tsv")" -ge 19 ]
}

@test "scene-cues: prints a t<TAB>t<TAB>scene row at a visual cut" {
  # testsrc never crosses the 0.02 scene score, so cut black -> white at 2 s.
  cut="$WORK/cut.mp4"
  ffmpeg -hide_banner -loglevel error -f lavfi -i "color=c=black:s=640x360:r=30:d=2" \
    -f lavfi -i "color=c=white:s=640x360:r=30:d=2" \
    -filter_complex "[0][1]concat=n=2:v=1" -pix_fmt yuv420p "$cut"

  run "$SCENE" "$cut"
  [ "$status" -eq 0 ]
  [ "$output" = "$(printf '2.000\t2.000\tscene')" ]
}

# Slide a low-contrast grid by two pixels per frame. Lossless encoding keeps
# compression changes from looking like cuts in the stationary control.
grid_clip() {
  ffmpeg -v error -f lavfi -i "color=black:s=640x480:r=30:d=2,drawgrid=w=80:h=80:t=4:c=0x202020,crop=320:240:$1:$2" \
    -vf "${3:-null}" -c:v ffv1 "$WORK/grid.mkv"
}

@test "scene-cues: static content produces zero TSV rows" {
  grid_clip 0 0
  "$SCENE" "$WORK/grid.mkv" > "$WORK/static.tsv"
  [ ! -s "$WORK/static.tsv" ]
}

scene_to_dense() {
  RUN_STEP_FOREGROUND=1 bash "$SCRIPTS/run-step.sh" "$WORK" scene -- bash "$SCENE" "$1"
  awk '!/^#/' "$WORK/logs/scene.log" >> "$CUES"
  "$DENSE" "$1" "$CUES" "$WORK/out" 2
  [ -s "$WORK/out/index.tsv" ]
}

@test "scene-cues: empty result warns without becoming a cue in a merged step log" {
  grid_clip 0 0
  printf '0.5\t1.0\ttranscript\n' > "$CUES"
  scene_to_dense "$WORK/grid.mkv"
  grep -Fx '# no cues detected (not evidence of no interaction)' "$WORK/logs/scene.log"
  [ "$(cat "$CUES")" = "$(printf '0.5\t1.0\ttranscript')" ]
}

@test "scene-cues: recoverable decode errors do not break the dense pass" {
  clip="$WORK/damaged.ts"
  ffmpeg -v error -f lavfi -i testsrc2=s=320x240:r=30:d=6 -c:v libx264 -threads 1 -g 30 "$clip"
  dd if=/dev/zero of="$clip" bs=1 seek=$(( $(wc -c < "$clip") / 2 )) count=3000 conv=notrunc
  # Require actual decoder diagnostics and a successful decode.
  run ffmpeg -v error -nostdin -i "$clip" -f null -
  [ "$status" -eq 0 ]
  [ -n "$output" ]
  : > "$CUES"
  scene_to_dense "$clip"
  awk -F '\t' 'NF != 3 || $1 != $2 || $3 != "scene" { exit 1 } END { if (!NR) exit 1 }' "$CUES"
}

@test "scene-cues: one isolated grid shift is not sustained motion" {
  grid_clip '2*gte(n\,30)' 0
  "$SCENE" "$WORK/grid.mkv" > "$WORK/shift.tsv"
  [ ! -s "$WORK/shift.tsv" ]
}

@test "scene-cues: a long still interval separates grid shifts" {
  grid_clip '2*floor(n/20)' 0
  "$SCENE" "$WORK/grid.mkv" > "$WORK/spaced.tsv"
  [ ! -s "$WORK/spaced.tsv" ]
}

@test "scene-cues: a small blinking patch stays below the noise floor" {
  grid_clip 0 0 "drawbox=w=16:h=16:c=gray:t=fill:enable='mod(n,2)'"
  "$SCENE" "$WORK/grid.mkv" > "$WORK/noise.tsv"
  [ ! -s "$WORK/noise.tsv" ]
}

check_pan() {
  grid_clip "$@"
  run "$SCENE" "$WORK/grid.mkv"
  [ "$status" -eq 0 ]
  printf 'cues: %s\n' "$output"
  [[ "$output" =~ ^[0-9]+\.[0-9]+$'\t' ]] || false
  printf '%s\n' "$output" | awk -F '\t' '
    NF != 3 || $1 != $2 || $1 <= 0 || $1 >= 2 || $3 != "scene" { exit 1 }
    END { if (NR > 2) exit 1 }'
}

@test "scene-cues: horizontal swipe produces cues" {
  check_pan '2*n' 0
}

@test "scene-cues: vertical scroll produces cues" {
  check_pan 0 '2*n'
}

@test "scene-cues: duplicated horizontal swipe frames produce cues" {
  check_pan '2*n' 0 fps=60
}

@test "scene-cues: duplicated vertical scroll frames produce cues" {
  check_pan 0 '2*n' fps=60
}

@test "scene-cues: fails cleanly on a missing video" {
  run "$SCENE" "$WORK/nope.mp4"
  [ "$status" -eq 1 ]
  [[ "$output" == *"video not found"* ]]
}

@test "dense-windows: index uses real extracted-frame PTS on a 1fps source (#279)" {
  # Seeking to 0.25 s in a 1 fps video drops source frame 0, so the first
  # extracted frame is ~0.8 s after the window start, not at it.
  slow="$WORK/slow.mp4"
  ffmpeg -hide_banner -loglevel error -f lavfi -i testsrc=size=640x360:rate=1 \
    -t 6 -pix_fmt yuv420p "$slow"
  printf '0.25\t3.25\tclick\n' > "$WORK/slow.tsv"

  run "$DENSE" "$slow" "$WORK/slow.tsv" "$WORK/out" 10 0 0
  [ "$status" -eq 0 ] || { printf '%s\n' "$output"; return 1; }

  # Output -t 3 keeps relative PTS 0.8..2.9 -> 22 frames.
  [ "$(wc -l < "$WORK/out/frames.tsv" | tr -d ' ')" -eq 22 ]

  # Independent PTS of every frame the same extraction produces (showinfo
  # also logs frames past the output limit, so keep the first 22).
  want="$(ffmpeg -hide_banner -nostdin -ss 0.250 -i "$slow" -t 3.000 \
      -vf 'fps=10,scale=480:-2,showinfo' -frames:v 30 -f null - 2>&1 \
    | sed -n 's/.*Parsed_showinfo.* n: *[0-9]* .*pts_time:\([0-9.]*\).*/\1/p' \
    | head -n 22 | awk '{ printf "%.3f\n", 0.25 + $1 }')"
  [ "$(printf '%s\n' "$want" | head -1)" = "1.050" ]

  got="$(cut -f3 "$WORK/out/frames.tsv")"
  [ "$got" = "$want" ] || { printf 'got:\n%s\nwant:\n%s\n' "$got" "$want"; return 1; }

  # Tile numbering restarts per sheet and totals match the index.
  [ "$(awk -F'\t' '{ n += $4 } END { print n }' "$WORK/out/index.tsv")" -eq "$(wc -l < "$WORK/out/frames.tsv" | tr -d ' ')" ]
  [ "$(awk -F'\t' '$1 == "sheet_002.jpg" && $2 == 0 { print $3 }' "$WORK/out/frames.tsv")" = "3.050" ]

  # index.tsv starts every sheet at its first tile's real PTS.
  expected="$(printf '%s\n' \
    "sheet_001.jpg	1.050	10	20	click" \
    "sheet_002.jpg	3.050	10	2	click")"
  [ "$(cat "$WORK/out/index.tsv")" = "$expected" ] || {
    printf 'got:\n%s\nwant:\n%s\n' "$(cat "$WORK/out/index.tsv")" "$expected"
    return 1
  }
}

@test "dense-windows: PNGs and PTS rows stay one-to-one when ffmpeg output sync would duplicate (#279)" {
  # Bursty variable-frame-rate video with an audio track, like a screen
  # recording with mic: after seeking to 2.27 s the first frame lands 0.5 s in,
  # and the image2 muxer's default cfr sync pads that gap with duplicate PNGs
  # that showinfo never sees (30 PNGs, 29 PTS rows).
  vfr="$WORK/vfr.mp4"
  ffmpeg -hide_banner -loglevel error -f lavfi -i testsrc=size=640x360:rate=60 \
    -f lavfi -i sine=d=6 -t 6 \
    -vf "select='lt(mod(t,3),0.4)+lt(mod(t,0.7),0.05)',settb=1/600" \
    -fps_mode vfr -video_track_timescale 600 -pix_fmt yuv420p -c:a aac -shortest "$vfr"
  printf '2.27\t5.27\tclick\n' > "$WORK/vfr.tsv"

  # Precondition: this input really makes default output sync duplicate.
  mkdir -p "$WORK/dup"
  ffmpeg -hide_banner -nostdin -ss 2.270 -i "$vfr" -t 3.000 \
    -vf 'fps=10,showinfo,scale=480:-2' -frames:v 30 "$WORK/dup/f_%05d.png" 2> "$WORK/dup.log"
  grep -Eq 'dup=[1-9]' "$WORK/dup.log" || { cat "$WORK/dup.log"; return 1; }

  run "$DENSE" "$vfr" "$WORK/vfr.tsv" "$WORK/out" 10 0 0
  [ "$status" -eq 0 ] || { printf '%s\n' "$output"; return 1; }

  # Frames actually decoded in the window (independent passthrough extraction,
  # showinfo logs past the output limit, so keep those before t=3).
  want="$(ffmpeg -hide_banner -nostdin -ss 2.270 -i "$vfr" -t 3.000 \
      -vf 'fps=10,showinfo' -fps_mode passthrough -f null - 2>&1 \
    | sed -n 's/.*Parsed_showinfo.* n: *[0-9]* .*pts_time:\([0-9.]*\).*/\1/p' \
    | awk '$1 < 3 { printf "%.3f\n", 2.27 + $1 }')"
  [ "$(printf '%s\n' "$want" | head -1)" = "2.770" ]
  [ "$(printf '%s\n' "$want" | wc -l | tr -d ' ')" -eq 25 ]

  got="$(cut -f3 "$WORK/out/frames.tsv")"
  [ "$got" = "$want" ] || { printf 'got:\n%s\nwant:\n%s\n' "$got" "$want"; return 1; }

  # One tile per real frame: no duplicate timestamps, totals match the index.
  [ -z "$(printf '%s\n' "$got" | uniq -d)" ]
  [ "$(awk -F'\t' '{ n += $4 } END { print n }' "$WORK/out/index.tsv")" -eq 25 ]
  [ "$(cut -f1-4 "$WORK/out/index.tsv")" = "$(printf 'sheet_001.jpg\t2.770\t10\t20\nsheet_002.jpg\t4.770\t10\t5')" ]
}

@test "dense-windows: frames.tsv agrees with index.tsv on a 30fps source" {
  run "$DENSE" "$VIDEO" "$CUES" "$WORK/out" 10 0.5 0.5
  [ "$status" -eq 0 ]
  # Each sheet's index start is its tile 0 time, and tile i sits at start + i/fps.
  awk -F'\t' '
    NR == FNR { start[$1] = $2; fps[$1] = $3; next }
    { want = sprintf("%.3f", start[$1] + $2 / fps[$1]); if ($3 != want) { print "mismatch", $0, want; bad = 1 } }
    END { exit bad }
  ' "$WORK/out/index.tsv" "$WORK/out/frames.tsv"
  [ "$(wc -l < "$WORK/out/frames.tsv" | tr -d ' ')" -eq 43 ]
}
