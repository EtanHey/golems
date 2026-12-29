#!/bin/bash
# Sourced by the public stalker-brainlayer.sh entry.

unresolved_digest() {
    echo "Digest delivery requires reconciliation before retry" >&2
    write_brainlayer_status "$stream_dir" unresolved "$stored_count" "$queued_count" "$total_count" "$replay_file"
    return 75
}

ingest_run() {
    local stream_dir="$1"
    local dry_run="$2"
    [ -d "$stream_dir" ] || { echo "ingest-run: stream directory not found: $stream_dir" >&2; return 2; }

    local payloads_file pending_file replay_file state_file total_count stored_count queued_count payload status record_key batch_status
    local digest_key="" pending_digest="" unresolved=0
    payloads_file="$(mktemp)"
    pending_file="$(mktemp)"
    replay_file="$stream_dir/orphaned_stores.jsonl"
    state_file="$stream_dir/.brainlayer-store-state.jsonl"
    build_brain_payloads "$stream_dir" > "$payloads_file"
    total_count=$(wc -l < "$payloads_file" | tr -d ' ')
    stored_count=0
    queued_count=0

    if [ "$dry_run" = "1" ]; then
        cat "$payloads_file"
        rm -f "$payloads_file" "$pending_file"
        return 0
    fi

    while IFS= read -r payload; do
        [ -n "$payload" ] || continue
        record_key="$(payload_record_key "$payload")"
        if [[ "$record_key" == human-digest:* ]]; then
            digest_key="$record_key"
            rm -f "$stream_dir/.stage-brainlayer.done"
            if ! digest_writer check "$state_file" "$digest_key"; then
                unresolved=1
                continue
            fi
        fi
        if store_state_has "$state_file" "$record_key" "stored" "$payload"; then
            stored_count=$((stored_count + 1))
            continue
        fi
        if [ "$record_key" = "$digest_key" ]; then pending_digest="$digest_key"; fi
        printf '%s\n' "$payload" >> "$pending_file"
    done < "$payloads_file"

    batch_status=0
    if [ -s "$pending_file" ]; then
        store_payloads "$pending_file" "$state_file" "$pending_digest" || batch_status=$?
    fi
    if [ "$batch_status" = 124 ]; then
        rm -f "$payloads_file" "$pending_file"
        return 124
    fi
    if [ -n "$digest_key" ] && [ "$unresolved" = 0 ] && ! digest_writer check "$state_file" "$digest_key"; then
        unresolved=1
    fi

    while IFS= read -r payload; do
        [ -n "$payload" ] || continue
        record_key="$(payload_record_key "$payload")"
        if [ "$record_key" = "$digest_key" ] && [ "$unresolved" = 1 ]; then continue; fi
        if store_state_has "$state_file" "$record_key" "stored" "$payload"; then
            stored_count=$((stored_count + 1))
        else
            if ! store_state_has "$state_file" "$record_key" "queued" "$payload"; then
                queue_payload "$replay_file" "brain_store_failed" "$payload"
                append_store_state "$state_file" "$record_key" "queued" "$payload"
            fi
            queued_count=$((queued_count + 1))
        fi
    done < "$pending_file"

    rm -f "$payloads_file" "$pending_file"

    if [ "$unresolved" = 1 ]; then unresolved_digest; return; fi
    if [ "$batch_status" -ne 0 ]; then
        printf 'BrainLayer batch process exited with status %s; unfinished payloads were queued\n' "$batch_status" >&2
    fi

    if [ "$queued_count" -gt 0 ] || [ "$((stored_count + queued_count))" -ne "$total_count" ]; then
        status="queued"
    else
        status="stored"
    fi
    write_brainlayer_status "$stream_dir" "$status" "$stored_count" "$queued_count" "$total_count" "$replay_file"
    if [ "$queued_count" -eq 0 ] && [ "$((stored_count + queued_count))" -eq "$total_count" ]; then
        mark_stalker_stage_done "$stream_dir" "brainlayer"
    fi
}

queue_unfinished_run() {
    local stream_dir="$1"
    local reason="$2"
    [ -d "$stream_dir" ] || { echo "queue-run: stream directory not found: $stream_dir" >&2; return 2; }

    local payloads_file replay_file state_file total_count stored_count queued_count payload record_key status
    local unresolved=0
    payloads_file="$(mktemp)"
    replay_file="$stream_dir/orphaned_stores.jsonl"
    state_file="$stream_dir/.brainlayer-store-state.jsonl"
    build_brain_payloads "$stream_dir" > "$payloads_file"
    total_count=$(wc -l < "$payloads_file" | tr -d ' ')
    stored_count=0
    queued_count=0

    while IFS= read -r payload; do
        [ -n "$payload" ] || continue
        record_key="$(payload_record_key "$payload")"
        if [[ "$record_key" == human-digest:* ]]; then
            rm -f "$stream_dir/.stage-brainlayer.done"
            if ! digest_writer check "$state_file" "$record_key"; then
                unresolved=1
                continue
            fi
        fi
        if store_state_has "$state_file" "$record_key" "stored" "$payload"; then
            stored_count=$((stored_count + 1))
            continue
        fi
        if ! store_state_has "$state_file" "$record_key" "queued" "$payload"; then
            queue_payload "$replay_file" "$reason" "$payload"
            append_store_state "$state_file" "$record_key" "queued" "$payload"
        fi
        queued_count=$((queued_count + 1))
    done < "$payloads_file"

    rm -f "$payloads_file"
    if [ "$unresolved" = 1 ]; then unresolved_digest; return; fi
    if [ "$queued_count" -eq 0 ] && [ "$((stored_count + queued_count))" -eq "$total_count" ]; then
        status="stored"
        mark_stalker_stage_done "$stream_dir" "brainlayer"
    else
        status="queued"
    fi
    write_brainlayer_status "$stream_dir" "$status" "$stored_count" "$queued_count" "$total_count" "$replay_file"
}
