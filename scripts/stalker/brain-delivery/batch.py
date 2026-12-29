"""Batch adapter and stored-row format. Load BrainLayer only in the adapter."""
import hashlib
import json
import os
import sys
from datetime import datetime, timezone


def record_key(payload):
    for tag in payload.get("tags") or []:
        if tag.startswith("record:"):
            return tag.split(":", 1)[1]
    return "unknown"


def stored_row(payload, chunk_id):
    record = {
        "record": record_key(payload),
        "chunk_id": chunk_id,
        "status": "stored",
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if record["record"] == "curated-gems":
        record["content_hash"] = hashlib.sha256(payload["content"].encode()).hexdigest()
    return (json.dumps(record, sort_keys=True) + "\n").encode()


def append_stored(state_file, payload, chunk_id):
    os.makedirs(os.path.dirname(state_file), exist_ok=True)
    with open(state_file, "ab+") as handle:
        if handle.tell():
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                handle.write(b"\n")
        handle.write(stored_row(payload, chunk_id))
        handle.flush()
        os.fsync(handle.fileno())


def store_one(store, store_memory, payload):
    try:
        result = store_memory(
            store=store,
            embed_fn=None,
            content=payload["content"],
            memory_type=payload.get("memory_type", "note"),
            project=payload.get("project"),
            tags=payload.get("tags") or [],
            importance=payload.get("importance"),
        )
        chunk_id = result.get("id") if isinstance(result, dict) else None
        if not isinstance(chunk_id, str) or not chunk_id.strip():
            raise ValueError("BrainLayer returned no durable chunk id")
        return chunk_id
    except Exception as exc:
        print(f"BrainLayer store failed: {exc}", file=sys.stderr)
        return None


def main():
    try:
        from brainlayer.paths import get_db_path
        from brainlayer.store import store_memory
        from brainlayer.vector_store import VectorStore
        store = VectorStore(get_db_path())
    except Exception as exc:
        print(f"BrainLayer batch startup failed: {exc}", file=sys.stderr)
        raise SystemExit(1)

    if sys.argv[1] == "--channel":
        # A run with a digest has a separate lock owner. Only that owner
        # can issue a request or publish an ID. Never inherit its directory.
        import socket
        with socket.socket(fileno=int(sys.argv[2])) as channel:
            os.set_inheritable(channel.fileno(), False)
            channel.sendall(b"ready\n")
            for line in channel.makefile("rb"):
                attempt, payload = json.loads(line)
                result = store_one(store, store_memory, payload)
                channel.sendall((json.dumps([attempt, result]) + "\n").encode())
        return

    # Preserve the file-based batch interface for runs without a digest.
    with open(sys.argv[1]) as pending:
        for line in pending:
            if line.strip():
                payload = json.loads(line)
                chunk_id = store_one(store, store_memory, payload)
                if chunk_id:
                    append_stored(sys.argv[2], payload, chunk_id)


if __name__ == "__main__":
    main()
