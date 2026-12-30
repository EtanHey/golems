#!/bin/bash
# Sourced by the public stalker-brainlayer.sh entry.

finish_delivery() {
    # The digest producer need not hold the delivery lock. Recheck the file
    # and its stored ID after counting, on both the normal and recovery paths.
    local status=queued
    if [ "$stored_count" -eq "$total_count" ] && [ "$queued_count" = 0 ] && [ "$unresolved" = 0 ]; then
        status=stored
        if { [ -n "$digest_key" ] || [ -s "$stream_dir/digest.md" ]; } &&
            ! digest_writer confirm "$state_file" "$digest_key"; then
            unresolved=1
            if [ -n "$digest_key" ]; then
                stored_count=$((stored_count - 1))
            else
                total_count=$((total_count + 1))
            fi
        fi
    fi
    if [ "$unresolved" = 1 ]; then
        status=unresolved
        digest_writer unmark "$state_file" || true
    fi
    write_brainlayer_status "$stream_dir" "$status" "$stored_count" "$queued_count" "$total_count" "$replay_file"
    case "$status" in
        stored) mark_stalker_stage_done "$stream_dir" "brainlayer" ;;
        unresolved) return 75 ;;
    esac
}

ingest_run() {
    local stream_dir="$1"
    local dry_run="$2"
    [ -d "$stream_dir" ] || { echo "ingest-run: stream directory not found: $stream_dir" >&2; return 2; }

    local payloads_file pending_file replay_file state_file total_count stored_count queued_count payload record_key batch_status
    local digest_key="" pending_digest="" unresolved=0
    local delivery_started delivery_python
    replay_file="$stream_dir/orphaned_stores.jsonl"
    state_file="$stream_dir/.brainlayer-store-state.jsonl"
    build_brain_payloads "$stream_dir" ingest
    total_count=$(wc -l < "$payloads_file" | tr -d ' ')
    stored_count=0
    queued_count=0

    if [ "$dry_run" = "1" ]; then
        cat "$payloads_file"
        rm -f "$payloads_file" "$pending_file"
        return 0
    fi
    # Resolve the operator's decision and retry under the same run lock.
    if [ "$#" -gt 2 ] && ! digest_writer reconcile "$state_file" "${@:3}"; then
        rm -f "$payloads_file" "$pending_file"
        return 75
    fi

    while IFS= read -r payload; do
        [ -n "$payload" ] || continue
        record_key="$(payload_record_key "$payload")"
        if [[ "$record_key" == human-digest:* ]]; then
            digest_key="$record_key"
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
        rm -f "$stream_dir/.stage-brainlayer.done"  # Only now is a new send certain.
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

    if [ "$batch_status" -ne 0 ] && [ "$unresolved" = 0 ]; then
        printf 'BrainLayer batch process exited with status %s; unfinished payloads were queued\n' "$batch_status" >&2
    fi
    finish_delivery
}

queue_unfinished_run() {
    local stream_dir="$1"
    local reason="$2"
    [ -d "$stream_dir" ] || { echo "queue-run: stream directory not found: $stream_dir" >&2; return 2; }

    local payloads_file replay_file state_file total_count stored_count queued_count payload record_key
    local digest_key="" unresolved=0
    local delivery_started delivery_python
    replay_file="$stream_dir/orphaned_stores.jsonl"
    state_file="$stream_dir/.brainlayer-store-state.jsonl"
    build_brain_payloads "$stream_dir" queue
    total_count=$(wc -l < "$payloads_file" | tr -d ' ')
    stored_count=0
    queued_count=0

    while IFS= read -r payload; do
        [ -n "$payload" ] || continue
        record_key="$(payload_record_key "$payload")"
        if [[ "$record_key" == human-digest:* ]]; then
            digest_key="$record_key"
            if ! digest_writer check "$state_file" "$record_key"; then
                unresolved=1
                continue
            fi
        fi
        if store_state_has "$state_file" "$record_key" "stored" "$payload"; then
            stored_count=$((stored_count + 1))
            continue
        fi
        rm -f "$stream_dir/.stage-brainlayer.done"
        if ! store_state_has "$state_file" "$record_key" "queued" "$payload"; then
            queue_payload "$replay_file" "$reason" "$payload"
            append_store_state "$state_file" "$record_key" "queued" "$payload"
        fi
        queued_count=$((queued_count + 1))
    done < "$payloads_file"

    rm -f "$payloads_file"
    finish_delivery
}
