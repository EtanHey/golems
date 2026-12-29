"""Force a second ingest between store dispatch and the first digest receipt."""
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
ENTRY = HERE.parent / "stalker/stalker-brainlayer.sh"
DIGEST = b"# Synthetic digest\nA single delivery.\n"
KEY = "human-digest:" + hashlib.sha256(DIGEST).hexdigest()

# The same fake is the executable store and the batch store_memory implementation.
# A detached process keeps any inheritable descriptors, but no stdio pipes. Its
# second handshake proves it lived through the independent recovery invocation.
STORE = r'''#!/usr/bin/env python3
import json, os, signal, subprocess, sys
from pathlib import Path

root = Path(os.environ["HOME"])

def store_memory(tags, **kwargs):
    key = next(t.split(":", 1)[1] for t in tags if t.startswith("record:"))
    if not key.startswith("human-digest:"):
        return {"id": "fixture-" + key}
    attempt = os.environ["ATTEMPT"]
    with (root / "calls").open("a") as log:
        print(attempt, key, file=log, flush=True)
        os.fsync(log.fileno())
    if attempt == "first":
        signal.alarm(60)
        with (root / "release").open("rb", buffering=0) as gate:
            subprocess.Popen([sys.executable, "-S", __file__, "detached"],
                             start_new_session=True, close_fds=False,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            if gate.read(1) != b"G":
                raise RuntimeError("missing store release")
        signal.alarm(0)
    return {"id": "chunk-" + attempt}

if __name__ == "__main__":
    if sys.argv[1:] == ["detached"]:
        signal.alarm(60)
        with (root / "finish").open("rb", buffering=0) as finish:
            (root / "events").write_bytes(b"R")
            if finish.read(1) == b"X":
                (root / "events").write_bytes(b"X")
    else:
        print(store_memory(**json.load(sys.stdin))["id"])
'''


class InterruptedDelivery(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(dir=HERE, prefix="delivery-race-")
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.run_dir = self.root / "fixture-2026-01-02"
        self.run_dir.mkdir()
        (self.run_dir / "digest.md").write_bytes(DIGEST)

        # Only our synthetic package is on PYTHONPATH. Disable site packages
        # even in the interpreter that the production batch adapter starts.
        python = self.root / "python3"
        python.write_text('#!/bin/sh\nexec "$FIXTURE_PYTHON" -S "$@"\n')
        python.chmod(0o700)
        package = self.root / "brainlayer"
        package.mkdir()
        (package / "__init__.py").touch()
        (package / "paths.py").write_text('def get_db_path(): return "unused"\n')
        (package / "vector_store.py").write_text('class VectorStore:\n    def __init__(self, path): pass\n')
        self.store = package / "store.py"
        self.store.write_text(STORE)
        self.store.chmod(0o700)
        self.env = {
            "HOME": str(self.root), "TMPDIR": str(self.root),
            "PATH": f"{self.root}:/usr/bin:/bin", "FIXTURE_PYTHON": sys.executable,
            "STALKER_BRAINLAYER_SRC": str(self.root), "STALKER_BRAINLAYER_PYTHON": str(python),
            "PYTHONDONTWRITEBYTECODE": "1", "STALKER_DELIVERY_LOCK_SECONDS": "0",
        }
        self.command = [str(ENTRY), "ingest-run", str(self.run_dir)]
        self.events = self.fifo("events")
        self.release = self.fifo("release")
        self.finish = self.fifo("finish")

    def fifo(self, name):
        path = self.root / name
        os.mkfifo(path)
        fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
        self.addCleanup(os.close, fd)
        return fd

    def event(self, expected):
        self.assertTrue(select.select([self.events], [], [], 15)[0], f"missing event {expected!r}")
        self.assertEqual(os.read(self.events, 1), expected)

    def calls(self):
        return (self.root / "calls").read_text().splitlines()

    def receipts(self):
        state = self.run_dir / ".brainlayer-store-state.jsonl"
        if not state.exists():
            return []
        rows = map(json.loads, state.read_text().splitlines())
        return [(row["status"], row.get("chunk_id")) for row in rows if row["record"] == KEY]

    def ingest(self, attempt):
        return subprocess.run(self.command, cwd=self.root, env=dict(self.env, ATTEMPT=attempt),
                              capture_output=True, text=True, timeout=15, start_new_session=True)

    def exercise(self, *, custom, interrupt):
        if custom:
            self.env["STALKER_BRAIN_STORE_CMD"] = str(self.store)
        first = subprocess.Popen(self.command, cwd=self.root, env=dict(self.env, ATTEMPT="first"),
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 start_new_session=True)
        try:
            try:
                self.event(b"R")
                self.assertEqual(self.calls(), [f"first {KEY}"])
                self.assertEqual(self.receipts(), [])
                if interrupt:
                    first.kill()  # Only the CLI holder, never the store or its process group.
                    self.assertEqual(first.wait(timeout=5), -signal.SIGKILL)
                retry = self.ingest("retry")
                before_release = self.calls()
                early_receipts = self.receipts()
                early_done = (self.run_dir / ".stage-brainlayer.done").exists()
            finally:
                os.write(self.release, b"G")
                # Even after the holder dies the receipt writer owns its stderr
                # pipe. Drain to EOF before reading state or starting recovery.
                _, errors = first.communicate(timeout=15)
            self.assertEqual(first.returncode, -signal.SIGKILL if interrupt else 0, errors)
            recovered = self.ingest("recover")
        finally:
            os.write(self.finish, b"X")
        self.event(b"X")

        self.assertEqual(before_release, [f"first {KEY}"],
                         f"duplicate digest dispatch before first ID (retry exit {retry.returncode}, "
                         f"early receipts {early_receipts}, early done {early_done}, "
                         f"recovery exit {recovered.returncode}, final receipts {self.receipts()})")
        self.assertNotEqual(retry.returncode, 0, "retry claimed success before acknowledgement")
        self.assertEqual(early_receipts, [])
        self.assertFalse(early_done)
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        self.assertEqual(self.calls(), [f"first {KEY}"])
        self.assertEqual(self.receipts(), [("stored", "chunk-first")])
        self.assertTrue((self.run_dir / ".stage-brainlayer.done").is_file())
        status = (self.run_dir / ".brainlayer-status").read_text().splitlines()
        for line in ("status=stored", "stored_count=4", "queued_count=0", "total_count=4"):
            self.assertIn(line, status)
        self.assertFalse((self.run_dir / "orphaned_stores.jsonl").exists())

    def test_command_live_holder(self):
        self.exercise(custom=True, interrupt=False)

    def test_command_killed_holder(self):
        self.exercise(custom=True, interrupt=True)

    def test_batch_live_holder(self):
        self.exercise(custom=False, interrupt=False)

    def test_batch_killed_holder(self):
        self.exercise(custom=False, interrupt=True)


if __name__ == "__main__":
    unittest.main()
