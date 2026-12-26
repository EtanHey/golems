#!/usr/bin/env bats

setup() {
    source "$BATS_TEST_DIRNAME/../lib/stream-helpers.sh"
    video="$BATS_TEST_TMPDIR/video"
    touch "$video"
    tick=0
    limit=3
    PORTABLE_STAT_DIALECT=bsd
    sleep() { tick=$((tick + 1)); }
    date() { echo "$tick"; }
    kill() { [ "$1" = -0 ] || return 1; [ "$tick" -lt "$limit" ]; }
    stalker_terminate_process_tree() { echo "$tick" > "$video.stopped"; }
    log="$video.log"
}

@test "watchdog leaves the recorder alone when the initial timestamp fails" {
    portable_stat() { [ "$tick" -gt 0 ] || return 1; echo 0; }
    limit=1
    run stalker_watch_file_growth "$video" 123 0 "$log"
    [ "$status" -eq 0 ]
    grep -q 'Cannot read timestamp' "$log"
    [ ! -e "$video.stopped" ]
}

@test "watchdog leaves the recorder alone when a later timestamp fails" {
    portable_stat() {
        if [ "$tick" -eq 0 ]; then echo 42; return; fi
        echo error >&2
        return 1
    }
    run stalker_watch_file_growth "$video" 123 0 "$log"
    [ "$status" -eq 0 ]
    [ -z "$output" ]
    [ "$(wc -l < "$log")" -eq 1 ]
    grep -q 'Cannot read timestamp' "$log"
    [ ! -e "$video.stopped" ]
}

@test "watchdog stops a stalled recorder on the next good read after a failure" {
    portable_stat() { [ "$tick" -ne 1 ] || return 1; echo 42; }
    run stalker_watch_file_growth "$video" 123 1 "$log"
    [ "$status" -eq 0 ]
    [ "$(cat "$video.stopped")" = 2 ]
    grep -q 'Cannot read timestamp' "$log"
    grep -q 'No file growth' "$log"
}

@test "watchdog tracks growth after an initial failure and logs a new failure once" {
    portable_stat() {
        case "$tick" in
            0|2|3) return 1 ;;
            *) echo "$tick" ;;
        esac
    }
    limit=4
    run stalker_watch_file_growth "$video" 123 0 "$log"
    [ "$status" -eq 0 ]
    [ "$(grep -c 'Cannot read timestamp' "$log")" -eq 2 ]
    [ ! -e "$video.stopped" ]
}
