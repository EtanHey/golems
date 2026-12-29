"""Digest delivery via real CLI calls and private synthetic adapters only."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_stalker_delivery_interruption as fixture
from test_stalker_delivery_interruption import DIGEST, KEY, STORE

# Count every call in the original fake, then choose how the ID reaches the
# writer. Check the directory itself, not just a particular descriptor number.
CHECK_LOCK = '''
def check_lock():
    run = (root / "fixture-2026-01-02").stat()
    for fd in os.listdir("/dev/fd"):
        try:
            info = os.fstat(int(fd))
        except OSError:
            continue
        if (run.st_dev, run.st_ino) == (info.st_dev, info.st_ino):
            (root / "leaked-lock").touch()
check_lock()
'''

FAULTS = '''
    if attempt == "lost":
        os._exit(71)
    if attempt == "malformed":
        return {"id": "  "}
    if attempt == "change":
        (root / "fixture-2026-01-02/digest.md").write_text("New version")
'''


class DeliveryFixture(unittest.TestCase):
    # Same hermetic run, FIFOs and source Python as the locked parent race.
    setUp = fixture.InterruptedDelivery.setUp
    fifo = fixture.InterruptedDelivery.fifo
    calls = fixture.InterruptedDelivery.calls
    receipts = fixture.InterruptedDelivery.receipts
    ingest = fixture.InterruptedDelivery.ingest
    event = fixture.InterruptedDelivery.event

    def prepare(self, custom):
        self.store.write_text(STORE.replace("def store_memory", CHECK_LOCK + "\ndef store_memory")
                              .replace('    if attempt == "first":', FAULTS + '    if attempt == "first":'))
        if custom:
            self.env["STALKER_BRAIN_STORE_CMD"] = str(self.store)
        else:
            # Check even before importing the fake package.
            wrapper = self.root / "adapter"
            wrapper.write_text("#!/usr/bin/env python3\nimport os, sys\nfrom pathlib import Path\n"
                               "root = Path(os.environ['HOME'])\n" + CHECK_LOCK +
                               "\nos.execv(sys.executable, [sys.executable, '-S', *sys.argv[1:]])\n")
            wrapper.chmod(0o700)
            self.env["STALKER_BRAINLAYER_PYTHON"] = str(wrapper)
        self.stage = self.run_dir / ".stage-brainlayer.done"
        self.state = self.run_dir / ".brainlayer-store-state.jsonl"
        self.replay = self.run_dir / "orphaned_stores.jsonl"
        self.journal = self.run_dir / (".brainlayer-digest-" + KEY.split(":")[1] + ".json")

    def queue(self):
        return subprocess.run([self.command[0], "queue-run", str(self.run_dir), "brain_store_timeout"],
                              cwd=self.root, env=self.env, capture_output=True, text=True, timeout=15)

    def tearDown(self):
        self.assertFalse((self.root / "leaked-lock").exists(), "adapter inherited the run lock")


class DigestRecovery(DeliveryFixture):
    def change_during_count(self, queue):
        self.prepare(True)
        if queue:
            self.assertEqual(self.ingest("saved").returncode, 0)
        # The last stored-row lookup runs after the writer has returned.
        # Replace the digest at that boundary before the stage can close.
        (self.root / "python3").write_text(
            '#!/bin/sh\nif [ "$4" = stored ] && [ "$3" = "' + KEY + '" ] && [ -s "$HOME/calls" ]; then\n'
            '  echo "Later digest" > "$HOME/fixture-2026-01-02/digest.md"\nfi\n'
            'exec "$FIXTURE_PYTHON" -S "$@"\n')
        proc = self.queue() if queue else self.ingest("saved")
        self.assertEqual((self.run_dir / "digest.md").read_text(), "Later digest\n")
        self.assertFalse(self.stage.exists(), "a stale receipt closed the run during accounting")
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(self.receipts(), [("stored", "chunk-saved")])
        self.assertEqual(self.ingest("new").returncode, 0)
        self.assertTrue(self.stage.exists())

    def test_change_during_ingest_accounting(self):
        self.change_during_count(False)

    def test_change_during_queue_accounting(self):
        self.change_during_count(True)

    def test_late_first_digest(self):
        self.prepare(True)
        (self.run_dir / "digest.md").unlink()
        self.store.write_text(self.store.read_text().replace(
            "    if not key.startswith", '    (root / "fixture-2026-01-02/digest.md").write_text("late")\n'
            '    if not key.startswith'))
        result = self.ingest("late")
        self.assertFalse(self.stage.exists(), "newly appeared digest marked complete without an ID")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.ingest("current").returncode, 0)
        self.assertTrue(self.stage.exists())

    def test_partial_batch_with_confirmed_digest(self):
        self.prepare(False)
        self.store.write_text(self.store.read_text().replace(
            '    if not key.startswith', '    if key == "curated-gems" and os.environ["ATTEMPT"] == "partial":\n'
            '        raise RuntimeError("fixture outage")\n    if not key.startswith'))
        first = self.ingest("partial")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(self.receipts(), [("stored", "chunk-partial")])
        self.assertFalse(self.stage.exists())
        self.assertIn("record:curated-gems", json.loads(self.replay.read_text())["payload"]["tags"])
        retry = self.ingest("recover")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertTrue(self.stage.exists())
        self.assertEqual(self.calls(), [f"partial {KEY}"])

    def uncertain(self, custom, fault):
        self.prepare(custom)
        first = self.ingest(fault)
        queued = self.queue()
        again = self.ingest("retry")
        self.assertEqual(self.calls(), [f"{fault} {KEY}"], "unconfirmed digest was dispatched twice")
        for proc in (first, queued, again):
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("reconcil", proc.stderr.lower())
            self.assertIn("digest hash", proc.stderr, "no reconciliation instructions")
        self.assertFalse(self.stage.exists())
        self.assertFalse(self.replay.exists(), "ambiguous digest entered the replay queue")
        self.assertEqual(self.receipts(), [])
        journal = json.loads(self.journal.read_text())
        self.assertEqual(journal["record"], KEY)
        self.assertNotIn("chunk_id", journal)
        self.assertIn("record:" + KEY, journal["payload"]["tags"])
        self.assertIn("status=unresolved", (self.run_dir / ".brainlayer-status").read_text())

    def test_batch_lost_response(self):
        self.uncertain(False, "lost")

    def test_command_lost_response(self):
        self.uncertain(True, "lost")

    def test_batch_malformed_response(self):
        self.uncertain(False, "malformed")

    def test_command_malformed_response(self):
        self.uncertain(True, "malformed")

    def test_digest_changes_while_storing(self):
        self.prepare(True)
        first = self.ingest("change")
        self.assertEqual(self.receipts(), [("stored", "chunk-change")])
        self.assertFalse(self.stage.exists(), "the old digest ID closed a new version")
        self.assertNotEqual(first.returncode, 0)
        again = self.ingest("new")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.calls(), [f"change {KEY}", "new human-digest:" + hashlib.sha256(b"New version").hexdigest()])
        self.assertTrue(self.stage.exists())

    def test_versions_are_independent(self):
        self.prepare(False)
        self.ingest("lost")
        (self.run_dir / "digest.md").write_bytes(b"new")
        result = self.ingest("other")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.stage.exists())
        (self.run_dir / "digest.md").write_bytes(DIGEST)
        result = self.ingest("retry")
        self.assertFalse(self.stage.exists(), "stale version left marked done")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls(), [f"lost {KEY}", "other human-digest:" + hashlib.sha256(b"new").hexdigest()])

    def test_blank_legacy_digest_id_is_not_confirmation(self):
        self.prepare(True)
        self.state.write_text(json.dumps({"record": KEY, "status": "stored", "chunk_id": "  "}) + "\n")
        result = self.queue()
        self.assertNotEqual(result.returncode, 0, "blank digest receipt counted as delivered")
        self.assertFalse(self.stage.exists())
        self.assertFalse((self.root / "calls").exists())

    def test_unreadable_attempt_stays_unresolved(self):
        self.prepare(True)
        self.journal.write_bytes(b'{"attempt":')
        result = self.ingest("retry")
        self.assertFalse((self.root / "calls").exists(), "discarded unreadable intent")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.journal.read_bytes(), b'{"attempt":')
        self.assertFalse(self.stage.exists())
        self.assertFalse(self.replay.exists())

    def test_startup_failure_can_retry(self):
        self.prepare(False)
        db = self.root / "brainlayer/vector_store.py"
        source = db.read_text()
        db.write_text("raise ImportError('fixture startup failure')\n")
        failed = self.ingest("offline")
        self.assertEqual(failed.returncode, 0, failed.stderr)
        self.assertFalse(self.journal.exists())
        self.assertEqual(len(self.replay.read_text().splitlines()), 4)
        self.assertFalse(self.stage.exists())
        db.write_text(source)
        retry = self.ingest("recover")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(self.calls(), [f"recover {KEY}"])
        self.assertEqual(self.receipts(), [("queued", None), ("stored", "chunk-recover")])
        self.assertTrue(self.stage.exists())

    def test_missing_command_can_retry(self):
        self.prepare(True)
        self.env["STALKER_BRAIN_STORE_CMD"] = str(self.root / "missing")
        failed = self.ingest("offline")
        self.assertEqual(failed.returncode, 0, failed.stderr)
        self.assertFalse(self.journal.exists())
        self.assertEqual(len(self.replay.read_text().splitlines()), 4)
        self.env["STALKER_BRAIN_STORE_CMD"] = str(self.store)
        retry = self.ingest("recover")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(self.calls(), [f"recover {KEY}"])
        self.assertTrue(self.stage.exists())


class ReconcileDigest(DeliveryFixture):
    def decide(self, token, *action, attempt="manual"):
        return subprocess.run([self.command[0], "reconcile-digest", str(self.run_dir), token, *action],
                              cwd=self.root, env=dict(self.env, ATTEMPT=attempt),
                              capture_output=True, text=True, timeout=15)

    def test_hold_only_this_digest(self):
        self.prepare(False)
        self.store.write_text(self.store.read_text().replace(
            '    if not key.startswith', '    if key == "curated-gems" and os.environ["ATTEMPT"] == "lost":\n'
            '        raise RuntimeError("fixture outage")\n    if not key.startswith'))
        first = self.ingest("lost")
        token = json.loads(self.journal.read_bytes())["attempt"]
        later = [self.ingest("repair"), self.queue(), self.ingest("again")]
        self.assertEqual(self.calls(), [f"lost {KEY}"])
        self.assertFalse(self.stage.exists())
        self.assertIn("stored_count=3\nqueued_count=0", (self.run_dir / ".brainlayer-status").read_text())
        self.assertIn("record:curated-gems", json.loads(self.replay.read_text())["payload"]["tags"])
        tomorrow = self.root / "fixture-2026-01-03"
        tomorrow.mkdir()
        (tomorrow / "digest.md").write_bytes(DIGEST)
        self.command[-1] = str(tomorrow)
        self.assertEqual(self.ingest("tomorrow").returncode, 0)
        self.assertTrue((tomorrow / ".stage-brainlayer.done").exists())
        self.assertEqual(self.calls(), [f"lost {KEY}", f"tomorrow {KEY}"])
        for run in [first, *later]:
            self.assertEqual(run.returncode, 75)
            lines = [line for line in run.stderr.splitlines() if "reconcile-digest" in line]
            self.assertEqual(len(lines), 1, "missing one actionable hold instruction")
            for detail in ("BrainLayer", str(self.run_dir), KEY.split(":")[1], token, "--stored ID", "--resend"):
                self.assertIn(detail, lines[0])
            self.assertIn(lines[0], first.stderr)

    def test_record_verified_id(self):
        self.prepare(True)
        self.ingest("lost")
        journal = self.journal.read_bytes()
        token = json.loads(journal)["attempt"]
        self.assertNotEqual(self.decide(token, "--stored", " ").returncode, 0)
        self.env["STALKER_BRAINLAYER_DRY_RUN"] = "1"
        self.assertNotEqual(self.decide(token, "--resend").returncode, 0)
        del self.env["STALKER_BRAINLAYER_DRY_RUN"]
        self.assertEqual(self.journal.read_bytes(), journal)
        saved = self.decide(token, "--stored", "original-id")
        self.assertEqual(saved.returncode, 0, "could not record a verified ID")
        self.assertNotEqual(self.decide(token, "--resend").returncode, 0)
        self.assertEqual(self.ingest("again").returncode, 0)
        self.assertEqual(self.queue().returncode, 0)
        self.assertEqual(self.calls(), [f"lost {KEY}"])
        self.assertEqual(self.receipts(), [("stored", "original-id")])
        self.assertTrue(self.stage.exists())
        self.assertFalse(self.journal.exists())

    def test_resend_requires_current_attempt(self):
        self.prepare(False)
        self.ingest("lost")
        token = json.loads(self.journal.read_bytes())["attempt"]
        (self.run_dir / "digest.md").write_text("new")
        self.assertNotEqual(self.decide(token, "--resend").returncode, 0)
        (self.run_dir / "digest.md").write_bytes(DIGEST)
        # The operator rules out a commit, but the next call also loses its reply.
        self.assertNotEqual(self.decide(token, "--resend", attempt="lost").returncode, 0)
        current = self.journal.read_bytes()
        new_token = json.loads(current)["attempt"]
        self.assertNotEqual(token, new_token, "authorized retry never dispatched")
        self.assertNotEqual(self.decide(token, "--resend").returncode, 0, "stale decision repeated a send")
        self.assertNotEqual(self.decide(token, "--stored", "old").returncode, 0)
        self.assertEqual(self.journal.read_bytes(), current)
        self.assertEqual(self.decide(new_token, "--resend").returncode, 0)
        self.assertEqual(self.ingest("again").returncode, 0)
        self.assertEqual(self.queue().returncode, 0)
        self.assertEqual(self.calls(), [f"lost {KEY}", f"lost {KEY}", f"manual {KEY}"])
        self.assertEqual(self.receipts(), [("stored", "chunk-manual")])
        self.assertTrue(self.stage.exists())
        self.assertFalse(self.journal.exists())


if __name__ == "__main__":
    unittest.main()
