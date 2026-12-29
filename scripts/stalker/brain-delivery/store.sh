#!/bin/bash
# Sourced by the public stalker-brainlayer.sh entry.

digest_writer() {
    python3 -I -S -B "$SCRIPT_DIR/brain-delivery/digest_writer.py" "$@"
}

store_payloads() {
    local payloads_file="$1"
    local state_file="$2"
    local digest_key="$3"
    local brainlayer_src="${STALKER_BRAINLAYER_SRC:-$HOME/Gits/brainlayer/src}"
    local store_python="${STALKER_BRAINLAYER_PYTHON:-$brainlayer_src/../.venv/bin/python}"
    if [ -z "${STALKER_BRAIN_STORE_CMD:-}" ] && [ ! -x "$store_python" ]; then
        [ -z "${STALKER_BRAINLAYER_PYTHON:-}" ] || { echo "Configured BrainLayer Python is not executable" >&2; return 127; }
        store_python=python3
    fi
    if [ -n "$digest_key" ]; then
        # Only the trusted receipt writer shares the CLI's locked descriptor.
        DELIVERY_STARTED="$delivery_started" digest_writer store "$state_file" "$digest_key" "$payloads_file" "$brainlayer_src" "$store_python"
        return
    fi

    # In Bash 3.2 a redirection on a function call leaves a saved copy open.
    (exec 9<&-
     DELIVERY_STARTED="$delivery_started" exec "$delivery_python" -I -S -B "$SCRIPT_DIR/brain-delivery/deadline.py" \
         /bin/bash "$SCRIPT_DIR/brain-delivery/store.sh" "$payloads_file" "$state_file" "$brainlayer_src" "$store_python")
}

store_without_digest() {
    local payloads_file="$1" state_file="$2" brainlayer_src="$3" store_python="$4"
    if [ -n "${STALKER_BRAIN_STORE_CMD:-}" ]; then
        # STALKER_BRAIN_STORE_CMD is a single executable path. Use a wrapper script
        # when test fakes or local tools need additional arguments.
        local payload record_key chunk_id
        while IFS= read -r payload; do
            [ -n "$payload" ] || continue
            if chunk_id=$(printf '%s\n' "$payload" | "$STALKER_BRAIN_STORE_CMD") && [[ "$chunk_id" =~ ^[A-Za-z0-9][A-Za-z0-9_.:-]*$ ]]; then
                record_key="$(payload_record_key "$payload")"
                append_store_state "$state_file" "$record_key" "stored" "$payload" "$chunk_id"
            fi
        done < "$payloads_file"
        return
    fi

    PYTHONPATH="$brainlayer_src${PYTHONPATH:+:$PYTHONPATH}" "$store_python" - "$payloads_file" "$state_file" < "$SCRIPT_DIR/brain-delivery/batch.py"
}

queue_payload() {
    local replay_file="$1"
    local reason="$2"
    local payload="$3"
    mkdir -p "$(dirname "$replay_file")"
    PAYLOAD_JSON="$payload" python3 - "$replay_file" "$reason" <<'PY'
import json
import os
import sys
from datetime import datetime, timezone

replay_file = sys.argv[1]
reason = sys.argv[2]
payload = json.loads(os.environ["PAYLOAD_JSON"])
record = {
    "queued_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "intended_brain_store": True,
    "reason": reason,
    "payload": payload,
}
with open(replay_file, "a") as handle:
    handle.write(json.dumps(record, sort_keys=True) + "\n")
PY
}

payload_record_key() {
    local payload="$1"
    PAYLOAD_JSON="$payload" python3 - <<'PY'
import json
import os

payload = json.loads(os.environ["PAYLOAD_JSON"])
record = "unknown"
for tag in payload.get("tags") or []:
    if tag.startswith("record:"):
        record = tag.split(":", 1)[1]
        break
print(record)
PY
}

store_state_has() {
    local state_file="$1"
    local record_key="$2"
    local status="$3"
    [ -f "$state_file" ] || return 1
    PAYLOAD_JSON="$4" python3 - "$state_file" "$record_key" "$status" <<'PY'
import hashlib
import json
import os
import sys

state_file, record_key, status = sys.argv[1:4]
content = json.loads(os.environ["PAYLOAD_JSON"])["content"]
content_hash = hashlib.sha256(content.encode()).hexdigest()
found = False
with open(state_file, errors="replace") as handle:
    for line in handle:
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict) and record.get("record") == record_key and record.get("status") == status:
            if status == "stored" and record_key.startswith("human-digest:"):
                chunk = record.get("chunk_id")
                found = isinstance(chunk, str) and bool(chunk.strip())
                continue
            # The latest receipt wins. Legacy receipts have no fingerprint.
            found = record.get("content_hash", content_hash) == content_hash
sys.exit(0 if found else 1)
PY
}

append_store_state() {
    local state_file="$1"
    local record_key="$2"
    local status="$3"
    mkdir -p "$(dirname "$state_file")"
    PAYLOAD_JSON="$4" STALKER_CHUNK_ID="${5:-}" python3 - "$state_file" "$record_key" "$status" <<'PY'
import hashlib
import json
import os
import sys
from datetime import datetime, timezone

state_file, record_key, status = sys.argv[1:4]
record = {
    "record": record_key,
    "status": status,
    "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
}
if record_key == "curated-gems":
    content = json.loads(os.environ["PAYLOAD_JSON"])["content"]
    record["content_hash"] = hashlib.sha256(content.encode()).hexdigest()
if os.environ.get("STALKER_CHUNK_ID"):
    record["chunk_id"] = os.environ["STALKER_CHUNK_ID"]
with open(state_file, "ab+") as handle:
    if handle.tell():
        handle.seek(-1, os.SEEK_END)
        if handle.read(1) != b"\n":
            handle.write(b"\n")
    handle.write((json.dumps(record, sort_keys=True) + "\n").encode())
    handle.flush()
    os.fsync(handle.fileno())
PY
}

write_brainlayer_status() {
    local stream_dir="$1"
    local status="$2"
    local stored_count="$3"
    local queued_count="$4"
    local total_count="$5"
    local replay_file="$6"
    {
        printf 'status=%s\n' "$status"
        printf 'stored_count=%s\n' "$stored_count"
        printf 'queued_count=%s\n' "$queued_count"
        printf 'total_count=%s\n' "$total_count"
        printf 'replay_file=%s\n' "$replay_file"
        printf 'updated_at=%s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
    } > "$stream_dir/.brainlayer-status"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    set -euo pipefail
    SCRIPT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
    store_without_digest "$@"
fi
