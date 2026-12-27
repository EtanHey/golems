#!/usr/bin/env bats

setup() {
    source "$BATS_TEST_DIRNAME/../lib/stream-helpers.sh"
    STREAM_WHATSAPP_NOTIFY=1
    STREAM_WHATSAPP_RECIPIENT=fixture
    STALKER_WHATSAPP_QUEUE_DIR="$BATS_TEST_TMPDIR/queue"
    STALKER_WHATSAPP_ENDPOINTS=fixture
    curl() { return 1; }
}

@test "failed queue creation stops before the retry writer" {
    touch "$STALKER_WHATSAPP_QUEUE_DIR"
    _stalker_json_payload() { echo '{}'; }
    python3() { echo writer; }
    run notify_stalker_whatsapp example
    [ "$status" -eq 1 ]
    [[ "$output" != *writer* ]]
}

@test "failed retry write never announces a queued message" {
    _stalker_json_payload() { echo '{}'; }
    python3() { return 1; }
    run notify_stalker_whatsapp example
    [ "$status" -eq 1 ]
    [[ "$output" != *"queued for retry"* ]]
}
