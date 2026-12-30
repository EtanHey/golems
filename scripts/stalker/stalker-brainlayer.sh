#!/bin/bash
# Stalker Golem BrainLayer ingestion and digest contract.
#
# Subcommands:
#   ingest-run <stream-dir> [--dry-run]
#   reconcile-digest <stream-dir> <attempt> (--stored ID | --resend)
#   queue-run <stream-dir> <reason>
#   digest <stalker-root> <YYYY-MM-DD> [--dry-run]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/stream-helpers.sh
source "$SCRIPT_DIR/../lib/stream-helpers.sh"

AGENT_TAG="${STALKER_AGENT_TAG:-stalker-golem-codex-trackB}"
PROJECT="${STALKER_BRAINLAYER_PROJECT:-golems}"
DEFAULT_IMPORTANCE="${STALKER_BRAINLAYER_IMPORTANCE:-7}"

# shellcheck source=brain-delivery/store.sh
source "$SCRIPT_DIR/brain-delivery/store.sh"
# shellcheck source=brain-delivery/runs.sh
source "$SCRIPT_DIR/brain-delivery/runs.sh"
# shellcheck source=brain-delivery/digest.sh
source "$SCRIPT_DIR/brain-delivery/digest.sh"

usage() {
    cat >&2 <<'USAGE'
Usage:
  stalker-brainlayer.sh ingest-run <stream-dir> [--dry-run]
  stalker-brainlayer.sh queue-run <stream-dir> <reason>
  stalker-brainlayer.sh digest <stalker-root> <YYYY-MM-DD> [--dry-run]
USAGE
}

is_dry_run_env() {
    [ "${STALKER_BRAINLAYER_DRY_RUN:-${STALKER_BRAIN_STORE_DRY_RUN:-0}}" = "1" ]
}
build_brain_payloads() {
    local stream_dir="$1" mode="$2" generated result=0
    # Keep the directory descriptor open through receipt and queue writes.
    # The kernel releases its lock even if this invocation is interrupted.
    exec 9< "$stream_dir"
    generated="$(DELIVERY_LOCK_FD=9 DELIVERY_CODE_DIR="$SCRIPT_DIR/brain-delivery" PYTHONDONTWRITEBYTECODE=1 \
        python3 - "$stream_dir" "$AGENT_TAG" "$PROJECT" "$DEFAULT_IMPORTANCE" < "$SCRIPT_DIR/brain-delivery/payloads.py")" || result=$?
    # A waiting starter owns no scratch, even if an outer timer kills it.
    # Keep the existing payload-error artifacts for non-contention failures.
    case "$result" in
        75) return 1 ;;
        124) return 124 ;;
    esac
    payloads_file="$(mktemp)"
    if [ "$mode" = ingest ]; then pending_file="$(mktemp)"; fi
    if [ "$result" != 0 ]; then return "$result"; fi
    # Strip the internal timing header before emitting JSONL, including dry runs.
    read -r delivery_started delivery_python <<< "${generated%%$'\n'*}"
    printf '%s\n' "${generated#*$'\n'}" > "$payloads_file"
}

main() {
    [ "$#" -ge 1 ] || { usage; exit 2; }
    local command="$1"
    shift

    case "$command" in
        ingest-run)
            [ "$#" -ge 1 ] || { usage; exit 2; }
            local stream_dir="$1"
            shift
            local dry_run=0
            is_dry_run_env && dry_run=1
            while [ "$#" -gt 0 ]; do
                case "$1" in
                    --dry-run) dry_run=1 ;;
                    *) echo "Unknown ingest-run option: $1" >&2; usage; exit 2 ;;
                esac
                shift
            done
            ingest_run "$stream_dir" "$dry_run"
            ;;
        reconcile-digest)
            if is_dry_run_env || [ "$#" -lt 3 ] || [ "$#" -gt 4 ]; then
                echo "Outside dry run, use reconcile-digest <stream-dir> <attempt> with --stored ID or --resend." >&2
                return 2
            fi
            local stream_dir="$1"
            shift
            ingest_run "$stream_dir" 0 "$@"
            ;;
        queue-run)
            [ "$#" -eq 2 ] || { usage; exit 2; }
            queue_unfinished_run "$1" "$2"
            ;;
        digest)
            [ "$#" -ge 2 ] || { usage; exit 2; }
            local stalker_root="$1"
            local digest_date="$2"
            shift 2
            while [ "$#" -gt 0 ]; do
                case "$1" in
                    --dry-run) ;;
                    *) echo "Unknown digest option: $1" >&2; usage; exit 2 ;;
                esac
                shift
            done
            print_digest "$stalker_root" "$digest_date"
            ;;
        *)
            echo "Unknown command: $command" >&2
            usage
            exit 2
            ;;
    esac
}

main "$@"
