"""Own the run lock until a digest acknowledgement has a durable local receipt."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import socket
import subprocess
import sys
import tempfile
from contextlib import contextmanager

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from batch import append_stored, record_key, stored_row
from deadline import Expired, TIMEOUT_MESSAGE, deadline, managed

# Same open file description as the CLI. Never explicitly unlock either copy.
LOCK = 9


def publish(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        scratch = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(scratch, path)
            os.fsync(LOCK)
        finally:
            scratch.unlink(missing_ok=True)


def confirmed_id(rows, key):
    found = None
    for line in rows.splitlines():
        try:
            row = json.loads(line)
        except (ValueError, UnicodeError):
            continue  # Unrelated malformed legacy lines are preserved verbatim.
        if not isinstance(row, dict) or row.get("record") != key or row.get("status") != "stored":
            continue
        value = row.get("chunk_id")
        if not isinstance(value, str) or not value.strip() or (found and found != value):
            raise ValueError("missing or conflicting stored ID")
        found = value
    return found


def current_key(run):
    return "human-digest:" + hashlib.sha256((run / "digest.md").read_bytes()).hexdigest()


class Digest:
    def __init__(self, state, key):
        self.state = state
        self.key = key
        self.run = state.parent
        if not os.path.samestat(self.run.stat(), os.fstat(LOCK)):
            raise ValueError("run directory changed")
        if not re.fullmatch(r"human-digest:[0-9a-f]{64}", key):
            raise ValueError("invalid digest key")
        self.journal = self.run / (".brainlayer-digest-" + key.split(":")[1] + ".json")

    def recover(self, decision=None):
        try:
            rows = self.state.read_bytes()
        except FileNotFoundError:
            rows = b""
        stored = confirmed_id(rows, self.key)
        try:
            attempt = json.loads(self.journal.read_bytes())
        except FileNotFoundError:
            if decision:
                raise ValueError("no pending decision for the current digest")
            return stored
        if (attempt["run"] != self.run.name or attempt["record"] != self.key
                or not re.fullmatch("[0-9a-f]{32}", attempt["attempt"])
                or record_key(attempt["payload"]) != self.key):
            raise ValueError("attempt does not match run and digest")
        if decision:
            # A copied command must never decide a later attempt, even for
            # identical file bytes. Only the operator can rule out a late write.
            if attempt["attempt"] != decision[0] or stored or "chunk_id" in attempt:
                raise ValueError("stale decision or already confirmed receipt")
            if decision[1:] == ["--resend"]:
                self.journal.unlink()
                os.fsync(LOCK)
                return
            if (len(decision) != 3 or decision[1] != "--stored"
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", decision[2])):
                raise ValueError("expected --stored ID or --resend")
            attempt["chunk_id"] = decision[2]
            publish(self.journal, json.dumps(attempt).encode())
        chunk = attempt.get("chunk_id")
        if not isinstance(chunk, str) or not chunk.strip():
            command = shlex.join([str(HERE.parent / "stalker-brainlayer.sh"), "reconcile-digest",
                                  str(self.run.resolve()), attempt["attempt"]])
            sys.exit(f"Check BrainLayer or the configured store for run {self.run.name} and digest hash "
                     f"{self.key.split(':')[1]}, then run {command} --stored ID if it arrived or use "
                     "--resend instead only if it did not arrive and cannot still commit.")
        if stored is not None and stored != chunk:
            raise ValueError("receipt disagrees with acknowledged ID")
        if stored is None:
            if rows and not rows.endswith(b"\n"):
                rows += b"\n"
            publish(self.state, rows + stored_row(attempt["payload"], chunk))
        self.journal.unlink()
        os.fsync(LOCK)
        return chunk

    def check_version(self):
        if self.key != current_key(self.run):
            raise ValueError("digest changed during delivery")

    def write(self, payload, send):
        token = secrets.token_hex(16)
        if not record_key(payload).startswith("human-digest:"):
            chunk = send(token, payload)
            if chunk:
                append_stored(self.state, payload, chunk)
            return

        if record_key(payload) != self.key:
            raise ValueError("wrong digest in pending file")
        if self.recover() is not None:
            return
        self.check_version()
        attempt = dict(run=self.run.name, record=self.key, attempt=token, payload=payload)
        try:
            publish(self.journal, json.dumps(attempt).encode())
        except (OSError, Expired):
            # Even if replace succeeded and directory sync failed, this
            # writer knows send was never called. A later starter cannot.
            self.journal.unlink(missing_ok=True)
            raise
        chunk = send(token, payload)
        if not isinstance(chunk, str) or not chunk.strip():
            raise ValueError("no durable digest ID")
        attempt["chunk_id"] = chunk
        publish(self.journal, json.dumps(attempt).encode())
        self.recover()


@contextmanager
def batch_adapter(source, python, expires):
    # The adapter gets no run descriptor or payload file. A private channel
    # separates replies from arbitrary backend output.
    env = os.environ.copy()
    env["PYTHONPATH"] = source + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    parent, child = socket.socketpair()
    with parent, child, managed(
        [python, str(HERE / "batch.py"), "--channel", str(child.fileno())],
        expires, env=env, stdin=subprocess.DEVNULL, pass_fds=(child.fileno(),),
    ):
        child.close()
        try:
            with parent.makefile("rb") as replies:
                if replies.readline() != b"ready\n":
                    raise ValueError("batch failed before accepting records")

                def send(token, payload):
                    parent.sendall((json.dumps([token, payload]) + "\n").encode())
                    answer, chunk = json.loads(replies.readline())
                    if answer != token:
                        raise ValueError("unexpected store reply")
                    return chunk

                yield send
        finally:
            parent.close()


def store_pending(digest, pending, source, python):
    expires = deadline()
    command = os.environ.get("STALKER_BRAIN_STORE_CMD")
    with open(pending) as handle:
        payloads = [json.loads(line) for line in handle if line.strip()]
    if command:
        for payload in payloads:
            # Start the executable before recording intent. A launch failure
            # cannot have consumed the payload and remains ordinarily retryable.
            with managed([command], expires, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
                def send(_token, item):
                    out, _ = proc.communicate((json.dumps(item, sort_keys=True) + "\n").encode())
                    chunk = out.rstrip(b"\n")
                    if proc.returncode == 0 and re.fullmatch(rb"[A-Za-z0-9][A-Za-z0-9_.:-]*", chunk):
                        return chunk.decode()
                    return None

                digest.write(payload, send)
    else:
        with batch_adapter(source, python, expires) as send:
            for payload in payloads:
                digest.write(payload, send)


def main():
    mode, state, *args = sys.argv[1:]
    if mode == "reconcile":
        Digest(Path(state), current_key(Path(state).parent)).recover(args)
        return
    key, *args = args
    if mode == "confirm" and not key:
        if Path(state).with_name("digest.md").read_text(errors="replace").strip():
            raise ValueError("digest appeared during delivery")
        return
    digest = Digest(Path(state), key)
    if mode in ("check", "confirm"):
        chunk = digest.recover()
        if mode == "confirm" and not chunk:
            raise ValueError("no matching digest receipt")
        digest.check_version()
    elif mode == "store":
        store_pending(digest, *args)
    else:
        raise ValueError("unknown delivery operation")


if __name__ == "__main__":
    try:
        main()
    except Expired:
        print(TIMEOUT_MESSAGE, file=sys.stderr)
        sys.exit(124)
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as error:
        print(f"Digest delivery failed ({error}), check the receipt and retry ingest-run for the current file.",
              file=sys.stderr)
        sys.exit(75)
