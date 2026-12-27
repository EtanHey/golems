#!/usr/bin/env bats

setup() {
    source "$BATS_TEST_DIRNAME/../lib/stream-helpers.sh"
    CHAT_LOG="$BATS_TEST_TMPDIR/chat.log"
    echo example > "$CHAT_LOG"
}

@test "failed chat reads discard partial counts even without pipefail" {
    wc() { echo 12; return 1; }
    set +o pipefail
    run count_chat_lines "$CHAT_LOG"
    [ "$status" -eq 0 ]
    [ "$output" = 0 ]
}

@test "unreadable chat is absent for the remaining stream stages" {
    source "$BATS_TEST_DIRNAME/../stalker/process/inputs.sh"
    log() { :; }
    CHAT_IS_JSON=false
    chmod 000 "$CHAT_LOG"
    [ ! -r "$CHAT_LOG" ] || skip "runner can read mode 000"
    set -o pipefail
    [ "$(count_chat_lines "$CHAT_LOG")" = 0 ]
    prepare_stream_inputs
    [ -z "$CHAT_LOG" ]
}
