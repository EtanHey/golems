#!/usr/bin/env bats

setup() {
    cd "$BATS_TEST_TMPDIR"
    touch full-audio.wav volume-per-10s.txt volume-spikes.txt .stage-1d-spikes.done
    printf '30\n60\n' > silences.txt
    printf '%s\n' '#!/bin/bash' 'echo 90' > ffprobe
    printf '%s\n' '#!/bin/bash' 'for out; do :; done' \
        'if [[ -f interrupt && $out == *002.wav ]]; then exit 42; fi' \
        'echo audio > "$out"' > ffmpeg
    printf '%s\n' '#!/bin/bash' 'echo invented speech' > curl
    chmod +x ffmpeg ffprobe curl
}

audio() {
    env -i PATH="$PWD:$PATH" HOME="$PWD" TMPDIR="$PWD" bash -euo pipefail -c '
        source "$1/lib/stream-helpers.sh"
        source "$1/stalker/process/audio.sh"
        log() { :; }
        OUT_DIR=. STREAMER=fixture DATE=2026-01-01 WHISPER_MODEL=unused
        SEGMENT_MIN_DURATION=20 FAILED_SEGMENTS=0
        run_audio_stages
    ' _ "$BATS_TEST_DIRNAME/.."
}

@test "a short recording is transcribed once before completion" {
    printf '4\n10\n' > silences.txt
    printf '%s\n' '#!/bin/bash' 'echo 10' > ffprobe
    audio
    [ -f .stage-1e-transcript.done ]
    grep -Fq 'Segment 1 (10s)' transcript.md
    [ "$(grep -c 'invented speech' transcript.md)" -eq 1 ]
}

@test "short closing speech stays in the preceding segment" {
    printf '60\n' > silences.txt
    printf '%s\n' '#!/bin/bash' 'echo 70' > ffprobe
    audio
    grep -Fq 'Segment 1 (70s)' transcript.md
    [ "$(grep -c '^## ' transcript.md)" -eq 1 ]
}

@test "interruption on segment two never publishes a partial transcript" {
    touch interrupt
    run audio
    [ "$status" -eq 42 ]
    [ -f segment-001.wav ]
    [ ! -e .stage-1e-transcript.done ]
    [ ! -e transcript.md ]
    rm interrupt
    audio
    [ -f .stage-1e-transcript.done ]
    [ "$(grep -c 'invented speech' transcript.md)" -eq 3 ]
}

@test "a legacy transcript without its marker is rebuilt before completion" {
    printf '# Stream Transcript\n\n## [00:00] Segment 1 (30s)\n\npartial\n' > transcript.md
    audio
    [ -f .stage-1e-transcript.done ]
    [ "$(grep -c '^## ' transcript.md)" -eq 3 ]
    grep -Fq '## [01:00] Segment 3 (30s)' transcript.md
}
