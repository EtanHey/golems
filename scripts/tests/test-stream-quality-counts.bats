#!/usr/bin/env bats

setup() {
    source "$BATS_TEST_DIRNAME/../lib/stream-helpers.sh"
    dir="$BATS_TEST_TMPDIR"
    touch "$dir/gems.md"
    count_chat_lines() {
        echo read >> "$dir/reads"
        echo '### [later]' >> "$dir/gems.md"
        command wc -l < "$dir/chat.log" | tr -d ' '
        echo later >> "$dir/chat.log"
    }
    touch "$dir/chat.log"
}

@test "both failure markers keep the counts that failed quality" {
    run stalker_require_run_quality "$dir"
    [ "$status" -eq 1 ]
    for stage in run-quality chat; do
        grep -qx 'gem_count=0' "$dir/.stage-$stage.failed"
        grep -qx 'chat_count=0' "$dir/.stage-$stage.failed"
    done
    [ "$(cat "$dir/reads")" = read ]
}

@test "eligible delivery keeps the original missing chat count" {
    echo '### [first]' > "$dir/gems.md"
    stalker_require_run_quality "$dir"
    grep -qx 'gem_count=1' "$dir/.stage-chat.failed"
    grep -qx 'chat_count=0' "$dir/.stage-chat.failed"
    [ "$(cat "$dir/reads")" = read ]
}
