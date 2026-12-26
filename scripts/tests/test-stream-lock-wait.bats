#!/usr/bin/env bats

@test "an abandoned scorer lock fails clearly and stays in place" {
    source "$BATS_TEST_DIRNAME/../lib/stream-helpers.sh"
    mkdir "$BATS_TEST_TMPDIR/lock"
    local waits=0
    sleep() {
        waits=$((waits + 1))
        if [ "$waits" -gt 200 ]; then exit 99; fi
    }
    run stalker_acquire_circuit_lock "$BATS_TEST_TMPDIR"
    [ "$status" -eq 1 ]
    [[ "$output" == *"Timed out waiting for scorer lock"* ]] || false
    [ -d "$BATS_TEST_TMPDIR/lock" ]
}
