#!/usr/bin/env bats

setup() {
    cd "$BATS_TEST_TMPDIR"
    touch model.bin segment.wav
    printf '%s\n' '#!/bin/bash' 'echo server >>calls' 'printf "%s\n" "$SERVER"' > curl
    printf '%s\n' '#!/bin/bash' 'echo cli >>calls' 'printf "%s\n" "$CLI"' > whisper-cli
    chmod +x curl whisper-cli
}

transcribe() {
    env -i PATH="$PWD:$PATH" HOME="$PWD" STALKER_RETRY_SLEEP_BASE=0 \
        STALKER_TRANSCRIBE_ATTEMPTS=2 SERVER="$1" CLI="$2" bash -eu -c '
        source "$1"
        transcribe_segment_with_fallback segment.wav model.bin 1 . 2>diagnostics
    ' _ "$BATS_TEST_DIRNAME/../lib/stream-helpers.sh"
}

@test "truncated server JSON retries before falling back to plain text" {
    run transcribe '{"text":' 'a clear reply'
    [ "$status" -eq 0 ]
    [ "$output" = 'a clear reply' ]
    [ "$(cat calls)" = $'server\nserver\ncli' ]
}

@test "truncated CLI JSON exhausts retries and records the failed segment" {
    run transcribe '  {"text":' '{"result":'
    [ "$status" -eq 1 ]
    [ "$(cat calls)" = $'server\nserver\ncli\ncli' ]
    grep -q 'segment 1 transcription failed' transcription-failures.log
}

@test "filled speech wins over an empty first field" {
    run transcribe '{"text":"","transcription":"spoken","result":"later"}' unused
    [ "$status" -eq 0 ]
    [ "$output" = spoken ]
    [ "$(cat calls)" = server ]
}

@test "only strings supply speech and all empty strings mean silence" {
    run transcribe '{"text":42,"transcription":{},"result":"spoken"}' unused
    [ "$status" -eq 0 ]
    [ "$output" = spoken ]
    run transcribe '{"text":"","transcription":"","result":""}' unused
    [ "$status" -eq 0 ]
    [ -z "$output" ]
    [ "$(cat calls)" = $'server\nserver' ]
}

@test "blank speech yields to a filled alternative" {
    run transcribe '{"text":"  ","transcription":"spoken"}' unused
    [ "$status" -eq 0 ]
    [ "$output" = spoken ]
    [ "$(cat calls)" = server ]
}

@test "an empty speech field is a successful transcription" {
    run transcribe '{"text":""}' unused
    [ "$status" -eq 0 ]
    [ -z "$output" ]
    [ "$(cat calls)" = server ]
}
