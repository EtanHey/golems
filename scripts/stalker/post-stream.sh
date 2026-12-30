#!/bin/bash
# Post-stream handler — remuxes, processes, archives, and verifies completion.
#
# Usage: post-stream.sh <channel> <date>
# Example: post-stream.sh examplechannel 2026-02-23
#
# New watcher mode:
#   post-stream.sh <stream-dir> <video-file> <chat-log> <channel> [started-epoch]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/stream-helpers.sh
source "$SCRIPT_DIR/../lib/stream-helpers.sh"

log() { echo "[post-stream $(date '+%H:%M:%S')] $1"; }

stalker_timeout_seconds() {
    local duration="$1"
    local value multiplier
    if [[ "$duration" =~ ^([1-9][0-9]*)([smhd]?)$ ]]; then
        value="${BASH_REMATCH[1]}"
        case "${BASH_REMATCH[2]}" in
            ""|s) multiplier=1 ;;
            m) multiplier=60 ;;
            h) multiplier=3600 ;;
            d) multiplier=86400 ;;
        esac
        printf '%s\n' "$((value * multiplier))"
        return 0
    fi
    return 2
}

stalker_process_tree() {
    local pid="$1" child
    while IFS= read -r child; do
        [ -z "$child" ] || stalker_process_tree "$child"
    done < <(pgrep -P "$pid" 2>/dev/null || true)
    printf '%s\n' "$pid"
}

stalker_terminate_full_process_tree() {
    local pid="$1" kill_after="${2:-1}" child identity i
    local pids=() identities=()
    [[ "$pid" =~ ^[0-9]+$ ]] || return 2
    # Snapshot before TERM: an exiting parent can orphan a TERM-ignoring child.
    while IFS= read -r child; do
        identity="$(stalker_process_start_identity "$child" 2>/dev/null)" || {
            if [ ! -r "$STREAM_HELPERS_DIR/../hooks/proc_identity.py" ]; then
                log "WARNING: cannot read process identity for pid $child; helper $STREAM_HELPERS_DIR/../hooks/proc_identity.py missing or unreadable; watchdog cannot safely terminate it"
            else
                log "WARNING: cannot read process identity for pid $child; watchdog cannot safely terminate it"
            fi
            continue
        }
        pids+=("$child"); identities+=("$identity")
    done < <(stalker_process_tree "$pid")
    for child in "${pids[@]}"; do kill -TERM "$child" 2>/dev/null || true; done
    sleep "$kill_after"
    for ((i=0; i<${#pids[@]}; i++)); do
        identity="$(stalker_process_start_identity "${pids[$i]}" 2>/dev/null)" || continue
        [ "$identity" != "${identities[$i]}" ] || kill -KILL "${pids[$i]}" 2>/dev/null || true
    done
}

run_with_stalker_timeout() {
    local timeout_bin="$1"
    local duration="$2"
    local kill_after="${STALKER_BRAINLAYER_TIMEOUT_KILL_AFTER:-1}"
    local external_kill_after="$kill_after"
    shift 2

    # Probe the real helper before launching anything: existence alone does not
    # prove python3 can run it or this platform can provide process identities.
    local identity_helper="$STREAM_HELPERS_DIR/../hooks/proc_identity.py"
    if ! { [ -r "$identity_helper" ] && command -v python3 >/dev/null 2>&1 &&
        stalker_process_start_identity "$$" >/dev/null 2>&1; }; then
        if [ -z "$timeout_bin" ]; then
            timeout_bin="$(stalker_resolve_command timeout || stalker_resolve_command gtimeout || true)"
        fi
        if [ -z "$timeout_bin" ]; then
            log "ERROR: watchdog identity helper $identity_helper is unavailable (requires python3); refusing to start watched command without timeout/gtimeout"
            return 125
        fi
        log "WARNING: watchdog identity helper $identity_helper is unavailable (requires python3); using external timeout $timeout_bin"
    fi

    if [ -n "$timeout_bin" ]; then
        # GNU timeout treats -k 0 as disabled, while the built-in watchdog
        # treats zero as immediate escalation. Keep the public knob bounded in
        # both paths by mapping zero to the smallest whole-second grace.
        [ "$external_kill_after" = "0" ] && external_kill_after=1
        "$timeout_bin" --kill-after="${external_kill_after}s" "$duration" "$@"
        return
    fi

    local timeout_seconds command_pid watchdog_pid marker status
    timeout_seconds="$(stalker_timeout_seconds "$duration")" || {
        log "WARNING: invalid BrainLayer ingest timeout: $duration"
        return 125
    }
    marker="$(mktemp)"
    "$@" &
    command_pid=$!
    (
        sleep "$timeout_seconds"
        if kill -0 "$command_pid" 2>/dev/null; then
            printf 'timed-out\n' > "$marker"
            stalker_terminate_full_process_tree "$command_pid" "$kill_after"
        fi
    ) &
    watchdog_pid=$!

    status=0
    wait "$command_pid" || status=$?
    if [ ! -s "$marker" ]; then stalker_terminate_full_process_tree "$watchdog_pid" 0; fi
    # Once timeout fires, let its escalation finish even if the root exits first.
    wait "$watchdog_pid" 2>/dev/null || true

    if [ -s "$marker" ]; then
        status=124
    fi
    rm -f "$marker"
    return "$status"
}

queue_brainlayer_replay() {
    local stream_dir="$1"
    local reason="$2"
    if ! python3 -I -S -B "$SCRIPT_DIR/brain-delivery/deadline.py" --contract \
        "$CONTRACT_SCRIPT" queue-run "$stream_dir" "$reason"; then
        log "WARNING: failed to queue unfinished BrainLayer payloads for replay"
        return 1
    fi
}

stalker_has_durable_delivery_receipt() {
    local stream_dir="$1"
    node -e '
const { basename, join } = require("node:path");
const { readFileSync } = require("node:fs");
try {
  const streamDir = process.argv[1];
  const receipt = JSON.parse(readFileSync(join(streamDir, ".stalker-completion.json"), "utf8"));
  const eligible = [4, 5].includes(receipt.version) && ["published", "complete"].includes(receipt.status)
    || receipt.version === 3 && ["notified", "complete"].includes(receipt.status);
  if (!eligible || receipt.runName !== basename(streamDir)) process.exit(1);
} catch { process.exit(1); }
' "$stream_dir"
}

if [ "$#" -ge 4 ]; then
    if [ ! -d "$1" ]; then
        echo "ERROR: Watcher mode expects stream directory as first argument, got '$1'" >&2
        exit 1
    fi
    STREAM_DIR="$1"
    SOURCE_VIDEO="$2"
    TARGET_CHAT="$3"
    CHANNEL="$4"
    STARTED_EPOCH="${5:-0}"
    DATE="$(basename "$STREAM_DIR" | grep -oE '[0-9]{4}-[0-9]{2}-[0-9]{2}' | head -1 || date +%Y-%m-%d)"
else
    CHANNEL="${1:?Usage: post-stream.sh <channel> <date> OR <stream-dir> <video-file> <chat-log> <channel> [started-epoch]}"
    DATE="${2:?Usage: post-stream.sh <channel> <date> OR <stream-dir> <video-file> <chat-log> <channel> [started-epoch]}"
    BASE="$HOME/Gits/golems/docs.local/stalker-golem"
    STREAM_DIR="$BASE/${CHANNEL}-${DATE}"
    RECORDINGS="$BASE/recordings"
    LEGACY_VIDEO="$RECORDINGS/twitch-${CHANNEL}-${DATE}.mp4"
    SOURCE_VIDEO="$STREAM_DIR/video.mp4"
    TARGET_CHAT="$STREAM_DIR/chat.log"

    mkdir -p "$STREAM_DIR"

    if [ -f "$LEGACY_VIDEO" ] && [ ! -f "$SOURCE_VIDEO" ]; then
        log "Moving video: $LEGACY_VIDEO -> $SOURCE_VIDEO"
        mv "$LEGACY_VIDEO" "$SOURCE_VIDEO"
    fi

    LEGACY_CHAT="$RECORDINGS/twitch-${CHANNEL}-${DATE}.log"
    if [ -f "$LEGACY_CHAT" ] && [ ! -f "$TARGET_CHAT" ]; then
        log "Moving chat: $LEGACY_CHAT -> $TARGET_CHAT"
        mv "$LEGACY_CHAT" "$TARGET_CHAT"
    fi

    STARTED_EPOCH=0
fi

TARGET_VIDEO="$STREAM_DIR/video.mp4"
mkdir -p "$STREAM_DIR"
stalker_reconcile_interrupted_scoring_root "$(dirname "$STREAM_DIR")"

# Explicit re-process (STALKER_FORCE_RESCORE=1): clear the stage markers this
# script gates on so process-stream.sh runs again AND the digest re-fires. The
# env var propagates to the process-stream.sh child, which clears gems.md and
# its own notify/scoring markers. A re-process must re-process — silent
# skip-on-existing is exactly the failure class this change exists to kill.
if [ "${STALKER_FORCE_RESCORE:-0}" = "1" ]; then
    log "STALKER_FORCE_RESCORE=1 — clearing process + notified markers for a full re-process"
    rm -f "$STREAM_DIR/.stage-process.done" \
        "$STREAM_DIR/.stage-notified.done" \
        "$STREAM_DIR/.stage-complete-notify.done"
fi

RETENTION_REENTRY=0
if [ ! -f "$SOURCE_VIDEO" ]; then
    if [ "${STALKER_FORCE_RESCORE:-0}" != "1" ] && stalker_has_durable_delivery_receipt "$STREAM_DIR"; then
        RETENTION_REENTRY=1
        log "Original media is offloaded; resuming verified delivery retention"
    else
        log "ERROR: No video found at $SOURCE_VIDEO"
        exit 1
    fi
fi

if [ "$RETENTION_REENTRY" -eq 0 ]; then
    SOURCE_DURATION=$(video_duration_seconds "$SOURCE_VIDEO" || true)
    if ORPHAN_TAIL_REASON=$(stalker_orphan_tail_reason "$STREAM_DIR" "$CHANNEL" "$SOURCE_DURATION" "$STARTED_EPOCH"); then
        ORPHAN_TAIL_MARKER="$STREAM_DIR/.orphan-tail"
        {
            printf 'status=ORPHAN_TAIL\n'
            printf 'created_at=%s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
            printf 'channel=%s\n' "$CHANNEL"
            printf 'date=%s\n' "$DATE"
            printf 'stream_dir=%s\n' "$STREAM_DIR"
            printf 'source_video=%s\n' "$SOURCE_VIDEO"
            printf 'source_duration_seconds=%s\n' "$SOURCE_DURATION"
            printf '%s\n' "$ORPHAN_TAIL_REASON"
        } > "$ORPHAN_TAIL_MARKER"
        mark_stalker_stage_done "$STREAM_DIR" "orphan-tail"
        log "ORPHAN_TAIL: $ORPHAN_TAIL_REASON"
        log "ORPHAN_TAIL: wrote $ORPHAN_TAIL_MARKER; skipping remux/process/archive/notify"
        exit 0
    fi

    if [[ "$SOURCE_VIDEO" == *.ts ]] && [ "$SOURCE_VIDEO" != "$TARGET_VIDEO" ]; then
        if stalker_stage_done "$STREAM_DIR" "0-remux" && [ -f "$TARGET_VIDEO" ]; then
            log "Remux stage complete, using existing $TARGET_VIDEO"
        else
            log "Remuxing transport stream to mp4: $SOURCE_VIDEO -> $TARGET_VIDEO"
            bash "$STREAM_HELPERS_DIR/stream/background.sh" ffmpeg -nostdin -y -i "$SOURCE_VIDEO" -c copy "$TARGET_VIDEO" 2> "$STREAM_DIR/.remux.log"
            mark_stalker_stage_done "$STREAM_DIR" "0-remux"
        fi
    elif [ -f "$TARGET_VIDEO" ]; then
        log "Video already in place: $TARGET_VIDEO"
    else
        TARGET_VIDEO="$SOURCE_VIDEO"
    fi

    if [ ! -f "$TARGET_CHAT" ]; then
        log "WARNING: No chat log found"
        TARGET_CHAT=""
    fi

    CHAT_LINES=$(count_chat_lines "$TARGET_CHAT")
    VIDEO_SIZE=$(du -sh "$TARGET_VIDEO" | cut -f1)
    log "Ready: ${VIDEO_SIZE} video, ${CHAT_LINES} chat messages"

    if stalker_stage_done "$STREAM_DIR" "process"; then
        log "Process stage complete, skipping process-stream.sh"
    else
        log "Starting process-stream.sh..."
        STALKER_DEFER_DELIVERY=1 "$SCRIPT_DIR/process-stream.sh" "$TARGET_VIDEO" "$TARGET_CHAT"
        mark_stalker_stage_done "$STREAM_DIR" "process"
    fi
else
    CHAT_LINES=$(count_chat_lines "$TARGET_CHAT")
    VIDEO_SIZE="offloaded"
fi

GEM_COUNT=0
GEMS_FILE="$STREAM_DIR/gems.md"
if [ -f "$GEMS_FILE" ]; then
    GEM_COUNT=$(grep -c '^### \[' "$GEMS_FILE" 2>/dev/null || true)
    GEM_COUNT="${GEM_COUNT:-0}"
fi

CONTRACT_SCRIPT="${STALKER_CONTRACT_SCRIPT:-$SCRIPT_DIR/stalker-brainlayer.sh}"
BRAINLAYER_DRY_RUN=0
if [ "${STALKER_BRAINLAYER_DRY_RUN:-${STALKER_BRAIN_STORE_DRY_RUN:-0}}" = "1" ]; then
    BRAINLAYER_DRY_RUN=1
fi
DIGEST_QUALITY_STATUS=0
# Legacy success markers never skip the live delivery contract.
if [ "$RETENTION_REENTRY" -eq 1 ]; then
    if ! node "${STALKER_COMPLETION_SCRIPT:-$SCRIPT_DIR/stalker-complete-run.mjs}" "$STREAM_DIR"; then
        DIGEST_QUALITY_STATUS=75
    fi
elif ! stalker_require_run_quality "$STREAM_DIR" "$TARGET_CHAT" "digest"; then
    log "Stalker FAILED at stage 6: pipeline quality gate failed; delivery remains open"
    DIGEST_QUALITY_STATUS=75
    rm -f "$STREAM_DIR/.stage-brainlayer.done"
else
    log "Starting verified human digest, dashboard publication and retention..."
    if ! node "${STALKER_COMPLETION_SCRIPT:-$SCRIPT_DIR/stalker-complete-run.mjs}" "$STREAM_DIR"; then
        DIGEST_QUALITY_STATUS=75
    fi
fi

# Content-versioned payload keys provide idempotency; old stage markers do not.
BRAINLAYER_INGEST_TIMEOUT="${STALKER_BRAINLAYER_INGEST_TIMEOUT:-15m}"
if [ "$BRAINLAYER_DRY_RUN" = "1" ]; then
    log "Starting BrainLayer contract dry-run..."
    if ! "$CONTRACT_SCRIPT" ingest-run "$STREAM_DIR" --dry-run; then
        log "WARNING: BrainLayer contract dry-run failed"
    fi
else
    BRAINLAYER_TIMEOUT_BIN="$(stalker_resolve_command timeout || stalker_resolve_command gtimeout || true)"
    if [ -z "$BRAINLAYER_TIMEOUT_BIN" ]; then
        log "timeout/gtimeout not found; using built-in BrainLayer watchdog"
    fi
    log "Starting BrainLayer contract ingest (timeout: ${BRAINLAYER_INGEST_TIMEOUT})..."
    ingest_status=0
    DELIVERY_SUPERVISED=1 run_with_stalker_timeout "$BRAINLAYER_TIMEOUT_BIN" "$BRAINLAYER_INGEST_TIMEOUT" \
        "$CONTRACT_SCRIPT" ingest-run "$STREAM_DIR" || ingest_status=$?
    if [ "$ingest_status" -eq 124 ] || [ "$ingest_status" -eq 137 ]; then
        log "WARNING: BrainLayer contract ingest timed out; queueing unfinished payloads for replay"
        queue_brainlayer_replay "$STREAM_DIR" "brain_store_timeout" || true
    elif [ "$ingest_status" -ne 0 ]; then
        log "WARNING: BrainLayer contract ingest failed; queueing unfinished payloads for replay"
        queue_brainlayer_replay "$STREAM_DIR" "brain_store_failed" || true
    fi
fi

if [ "$DIGEST_QUALITY_STATUS" -ne 0 ]; then
    exit "$DIGEST_QUALITY_STATUS"
fi

if [ "$BRAINLAYER_DRY_RUN" != "1" ]; then
    node "$SCRIPT_DIR/stalker-run-contract.mjs" "$STREAM_DIR"
fi

if [[ "$STARTED_EPOCH" =~ ^[0-9]+$ ]] && [ "$STARTED_EPOCH" -gt 0 ]; then
    FINISHED_EPOCH=$(date +%s)
    log "Elapsed since recording start: $(stalker_format_duration $((FINISHED_EPOCH - STARTED_EPOCH)))"
fi

log "=== Done! Check: $STREAM_DIR/ ==="
