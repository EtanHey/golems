#!/usr/bin/env bats

@test "rescoring replaces the manifest and invalidates it even without JSON output" {
    cd "$BATS_TEST_TMPDIR"
    printf '%s\n' '#!/bin/bash' 'echo 90' > ffprobe
    printf '%s\n' '#!/bin/bash' 'exit 99' > agy
    chmod +x ffprobe agy
    run env -i PATH="$PWD:$PATH" HOME="$PWD" bash -euo pipefail -c '
        source "$1/lib/stream-helpers.sh"
        source "$1/stalker/process/inputs.sh"
        source "$1/stalker/process/outputs.sh"
        log() { :; }
        OUT_DIR=. GEMS_FILE=gems.md CHAT_LOG= VIDEO=video.mp4
        SPIKES_FILE=spikes VOLUME_FILE=volume STREAMER=fixture DATE=2026-01-01
        JSON_OUTPUT=true STALKER_FORCE_RESCORE=1
        for score in 4 9; do
            preflight_stream
            printf "### [00:05] Sample\n**Score:** %s/10 | **Type:** demo\nScored: 1\n" "$score" > gems.md
            run_manifest_stage
            grep -q "\"score\": $score" gems-manifest.json
            test -f .stage-5-manifest.done
        done
        JSON_OUTPUT=false
        preflight_stream
        test ! -e gems-manifest.json
        test ! -e .stage-5-manifest.done
    ' _ "$BATS_TEST_DIRNAME/.."
    [ "$status" -eq 0 ]
}
