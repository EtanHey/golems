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

@test "a failed JSON read leaves chat absent under errexit" {
    run env -i PATH="$PATH" bash -euo pipefail -c '
        source "$1"
        CHAT_LOG=$2
        OUT_DIR=$3
        CHAT_IS_JSON=true
        log() { echo "$1"; }
        python3() { return 1; }
        prepare_stream_inputs
        echo "remaining chat: <$CHAT_LOG>"
    ' _ "$BATS_TEST_DIRNAME/../stalker/process/inputs.sh" "$CHAT_LOG" "$BATS_TEST_TMPDIR"
    [ "$status" -eq 0 ]
    [ "${lines[1]}" = "Chat conversion failed, continuing without chat" ]
    [ "${lines[2]}" = "remaining chat: <>" ]
}

@test "partial conversion cannot supply chat on either rerun" {
    source "$BATS_TEST_DIRNAME/../stalker/process/inputs.sh"
    log() { :; }
    stalker_resolve_command() { echo stub; }
    OUT_DIR="$BATS_TEST_TMPDIR/output"
    mkdir "$OUT_DIR"
    STALKER_FORCE_RESCORE=0
    GEMS_FILE="$OUT_DIR/gems.md"
    input="$BATS_TEST_TMPDIR/messages.json"
    echo '[{"user":"a","message":"first"},{"message":"broken"}]' > "$input"
    for retry in "$input" ""; do
        CHAT_LOG="$input"
        CHAT_IS_JSON=true
        prepare_stream_inputs
        [ -z "$CHAT_LOG" ]
        CHAT_LOG="$retry"
        preflight_stream
        prepare_stream_inputs
        [ -z "$CHAT_LOG" ]
        [ -z "$(ls -A "$OUT_DIR")" ]
    done
    echo '[{"user":"a","message":"complete"}]' > "$input"
    CHAT_LOG="$input"
    prepare_stream_inputs
    [ "$(cat "$CHAT_LOG")" = "[00:00:00] a: complete" ]
    echo invalid > "$input"
    CHAT_LOG="$input"
    prepare_stream_inputs
    [ "$(cat "$CHAT_LOG")" = "[00:00:00] a: complete" ]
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
