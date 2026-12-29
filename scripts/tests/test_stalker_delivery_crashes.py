"""Crash the trusted writer at real journal boundaries, including a late reply."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_stalker_delivery_recovery import DeliveryFixture, KEY

# Install the barrier in the fixture interpreter only. Stop after a directory
# sync so each check names a durable boundary, not a timing window.
BARRIER = r'''
import json, os, runpy, signal, sys
from pathlib import Path

root = Path(os.environ["HOME"])
sync = os.fsync
def pause(fd):
    sync(fd)
    if fd != 9:
        return
    journals = list((root / "fixture-2026-01-02").glob(".brainlayer-digest-*.json"))
    if not journals:
        return
    attempt = json.loads(journals[0].read_bytes())
    receipt = journals[0].parent / ".brainlayer-store-state.jsonl"
    step = "intent"
    if "chunk_id" in attempt:
        step = "receipt" if attempt["record"] in receipt.read_text() else "ack"
    if step == "intent" and os.environ["CRASH"] == "sync-error":
        raise OSError("fixture could not sync intent")
    if step == os.environ["CRASH"]:
        (root / "events").write_bytes(b"B")
        signal.alarm(30)
        signal.pause()

sys.argv = sys.argv[sys.argv.index(os.environ["WRITER"]):]
if sys.argv[1] == "store":
    (root / "writer").write_text(str(os.getpid()))
    os.fsync = pause
runpy.run_path(sys.argv[0], run_name="__main__")
'''


class JournalRestart(DeliveryFixture):
    def test_receipt_without_final_newline_survives_retry(self):
        self.prepare(True)
        # The verifier accepts this file. Appending a different record must
        # leave the already confirmed digest readable on the next restart.
        self.state.write_text(json.dumps(dict(record=KEY, status="stored", chunk_id="saved")))
        first = self.ingest("repair")
        retry = self.ingest("repeat")
        self.assertFalse((self.root / "calls").exists(), "append lost a confirmed digest ID")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(self.receipts(), [("stored", "saved")])

    def seed(self, **fields):
        self.prepare(True)
        result = subprocess.run(self.command + ["--dry-run"], env=self.env, cwd=self.root,
                                capture_output=True, text=True, check=True, timeout=15)
        payloads = list(map(json.loads, result.stdout.splitlines()))
        self.state.write_text("".join(json.dumps(dict(record=key, status="stored", chunk_id="saved-" + key)) + "\n"
                                      for key in ("run-summary", "curated-gems", "replay-state")))
        journal = dict(run=self.run_dir.name, attempt="a" * 32, record=KEY, payload=payloads[-1])
        journal.update(fields)
        self.journal.write_text(json.dumps(journal))

    def test_intent_without_id_is_not_replayable(self):
        self.seed()
        queued = self.queue()
        self.assertFalse(self.replay.exists(), "queue fallback made an unresolved digest replayable")
        self.assertNotEqual(queued.returncode, 0)
        self.assertFalse(self.stage.exists())

    def test_queue_reconstructs_id_once(self):
        self.seed(chunk_id="saved-id")
        recovered = self.queue()
        self.assertEqual(self.receipts(), [("stored", "saved-id")], "lost acknowledged ID")
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        again = self.ingest("retry")
        self.assertEqual(again.returncode, 0)
        self.assertFalse((self.root / "calls").exists())
        self.assertEqual(self.receipts(), [("stored", "saved-id")])
        self.assertTrue(self.stage.exists())
        self.assertFalse(self.journal.exists())

    def test_conflicting_receipt(self):
        self.seed(chunk_id="saved-id")
        with self.state.open("a") as rows:
            print(json.dumps({"record": KEY, "status": "stored", "chunk_id": "conflict"}), file=rows)
        previous = self.journal.read_bytes()
        again = self.ingest("retry")
        self.assertFalse(self.stage.exists(), "conflicting IDs closed delivery")
        self.assertNotEqual(again.returncode, 0)
        self.assertEqual(self.journal.read_bytes(), previous)
        self.assertEqual(self.receipts(), [("stored", "conflict")])

    def test_wrong_run(self):
        self.seed(run="wrong-run", chunk_id="wrong")
        result = self.queue()
        self.assertNotEqual(result.returncode, 0, "foreign journal accepted")
        self.assertFalse(self.replay.exists())
        self.assertTrue(self.journal.exists())

    def test_crlf_digest_receipt_matches_raw_bytes(self):
        self.prepare(True)
        raw = b"Synthetic\r\ndigest\r\n"
        (self.run_dir / "digest.md").write_bytes(raw)
        result = self.ingest("crlf")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), ["crlf human-digest:" + hashlib.sha256(raw).hexdigest()])


class WriterDeath(DeliveryFixture):
    def install_barrier(self, custom):
        self.prepare(custom)
        (self.root / "barrier.py").write_text(BARRIER)
        (self.root / "python3").write_text(
            '#!/bin/sh\nfor arg in "$@"; do\n'
            '  case "$arg" in */digest_writer.py) WRITER="$arg" exec "$FIXTURE_PYTHON" -I -S -B '
            '"$HOME/barrier.py" "$@" ;; esac\ndone\nexec "$FIXTURE_PYTHON" -S "$@"\n')

    def failed_sync(self, custom):
        self.install_barrier(custom)
        self.env["CRASH"] = "sync-error"
        failed = self.ingest("unsent")
        self.assertIn("fixture could not sync intent", failed.stderr)
        self.assertFalse((self.root / "calls").exists())
        self.assertFalse(self.stage.exists())
        self.env["CRASH"] = "off"
        retry = self.ingest("healthy")
        self.assertEqual(retry.returncode, 0, "unsent digest blocked retry")
        self.assertEqual(failed.returncode, 0, failed.stderr)
        self.assertEqual(self.receipts(), [("queued", None), ("stored", "chunk-healthy")])
        self.assertEqual(self.calls(), [f"healthy {KEY}"])
        self.assertTrue(self.stage.exists())
        self.assertFalse(self.journal.exists())

    def test_batch_failed_sync(self):
        self.failed_sync(False)

    def test_command_failed_sync(self):
        self.failed_sync(True)

    def crash(self, step, custom):
        self.install_barrier(custom)
        late = step == "late"
        first = subprocess.Popen(self.command, cwd=self.root, start_new_session=True,
                                 env=dict(self.env, CRASH=step, ATTEMPT="first" if late else "saved"),
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            self.event(b"R" if late else b"B")
            first.kill()
            first.wait(timeout=5)
            writer = int((self.root / "writer").read_text())
            self.assertEqual(os.getpgid(writer), first.pid)
            os.kill(writer, signal.SIGKILL)
            if late:
                queued = self.queue()
                self.assertNotEqual(queued.returncode, 0)
                self.assertFalse(self.replay.exists(), "accepted digest was requeued")
        finally:
            if late:
                os.write(self.release, b"G")
                os.write(self.finish, b"X")
            first.communicate(timeout=15)
        if late:
            self.event(b"X")
        self.env["CRASH"] = "off"
        again = self.ingest("retry")
        if step in ("ack", "receipt"):
            self.assertEqual(again.returncode, 0, again.stderr)
            self.assertEqual(self.receipts(), [("stored", "chunk-saved")])
            self.assertEqual(self.calls(), [f"saved {KEY}"])
            self.assertTrue(self.stage.exists())
            self.assertFalse(self.journal.exists())
        else:
            self.assertNotEqual(again.returncode, 0)
            self.assertIn("reconcil", again.stderr.lower())
            self.assertFalse(self.stage.exists())
            self.assertFalse(self.replay.exists())
            self.assertEqual(self.receipts(), [])
            if late:
                self.assertEqual(self.calls(), [f"first {KEY}"])
            else:
                self.assertFalse((self.root / "calls").exists())

    def test_pre_handoff(self):
        self.crash("intent", True)

    def test_batch_after_id(self):
        self.crash("ack", False)

    def test_command_after_receipt(self):
        self.crash("receipt", True)

    def test_command_late_reply(self):
        self.crash("late", True)

    def test_batch_late_reply(self):
        self.crash("late", False)


if __name__ == "__main__":
    unittest.main()
