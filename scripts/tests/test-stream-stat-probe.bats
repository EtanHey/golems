#!/usr/bin/env bats

setup() {
    HOME="$BATS_TEST_TMPDIR"
    PORTABLE_STAT_CMD=fixture_stat
    unset PORTABLE_STAT_DIALECT
    fixture_stat() {
        if [ "$3" = . ]; then echo probe >> "$HOME/probes"; else echo 42; fi
    }
}

@test "recording watchdog probes stat only once across polls" {
    source "$BATS_TEST_DIRNAME/../lib/stream-helpers.sh"
    touch "$HOME/video"
    sleep() { :; }
    stalker_terminate_process_tree() { :; }
    stalker_watch_file_growth "$HOME/video" "$$" 0
    [ "$(cat "$HOME/probes")" = probe ]
}

@test "live guard shares one stat probe across size and timestamp reads" {
    local dir="$HOME/Gits/golems/docs.local/stalker-golem/sample-2026-01-01-000000"
    mkdir -p "$dir"
    touch "$dir/video.ts"
    yt-dlp() { return 1; }
    pgrep() { return 1; }
    sleep() { exit 0; }
    run source "$BATS_TEST_DIRNAME/../stalker/stalker-live-guard.sh" sample
    [ "$status" -eq 0 ]
    [[ "$output" == *"size=42"* ]] || false
    [ "$(cat "$HOME/probes")" = probe ]
}
