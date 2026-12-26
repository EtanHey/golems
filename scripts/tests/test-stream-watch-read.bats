#!/usr/bin/env bats

setup() {
    source "$BATS_TEST_DIRNAME/../lib/stream-helpers.sh"
    video="$BATS_TEST_TMPDIR/video"
    touch "$video"
    sleep() { :; }
    stalker_terminate_process_tree() { touch "$video.stopped"; }
}

@test "watchdog leaves the recorder alone when the initial timestamp fails" {
    portable_stat() { return 1; }
    sleep() { portable_stat() { echo 0; }; }
    run stalker_watch_file_growth "$video" "$$" 0
    [ "$status" -eq 1 ]
    [ ! -e "$video.stopped" ]
}

@test "watchdog leaves the recorder alone when a later timestamp fails" {
    portable_stat() { echo 42; }
    sleep() { portable_stat() { return 1; }; }
    run stalker_watch_file_growth "$video" "$$" 0
    [ "$status" -eq 1 ]
    [ ! -e "$video.stopped" ]
}
