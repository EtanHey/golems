"""The command a hold prints closes that hold, whatever evidence is broken."""
import hashlib
import json
import re
import shlex
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_stalker_delivery_recovery import DIGEST, DeliveryFixture, KEY

# The writer kills itself as soon as it has replaced the receipts.
KILL = """
import os, runpy, signal, sys
sys.argv = sys.argv[sys.argv.index(os.environ["WRITER"]):]
replace = os.replace
def replacing(src, dst):
    replace(src, dst)
    if str(dst).endswith("/.brainlayer-store-state.jsonl"):
        os.kill(os.getpid(), signal.SIGKILL)
os.replace = replacing
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class HoldFixture(DeliveryFixture):
    def command_in(self, text):
        found = re.findall(r"then run (.+?) --stored ID", text)
        self.assertEqual(len(found), 1, "the hold printed no single command: " + text)
        return shlex.split(found[0])

    def run_printed(self, text, *action):
        return subprocess.run([*self.command_in(text), *action], cwd=self.root,
                              env=dict(self.env, ATTEMPT="manual"), capture_output=True, text=True, timeout=15)

    def sent(self):
        return self.calls() if (self.root / "calls").exists() else []


class ClosableHold(HoldFixture):
    def rows(self, *ids):
        with self.state.open("a") as rows:
            for chunk in ids:
                print(json.dumps(dict(record=KEY, status="stored", chunk_id=chunk)), file=rows)

    def attempt(self, **fields):
        return json.dumps(dict(run=self.run_dir.name, record=KEY, attempt="a" * 32,
                               payload={"tags": ["record:" + KEY]}, **fields)).encode()

    def closes(self, *action, sends=(), receipts, marked):
        before = self.sent()
        held = [self.ingest("retry"), self.queue(), self.ingest("again")]
        for result in held:
            self.assertEqual(result.returncode, 75, result.stderr)
            self.assertEqual(self.command_in(result.stderr), self.command_in(held[0].stderr))
        self.assertEqual(self.stage.exists(), marked, "a hold changed the finished mark")
        self.assertEqual(self.sent(), before, "a hold sent the digest")
        self.assertFalse(self.replay.exists())
        closed = self.run_printed(held[0].stderr, *action)
        self.assertEqual(closed.returncode, 0, "the printed command did not close the hold: " + closed.stderr)
        self.assertEqual(self.ingest("next").returncode, 0)
        self.assertEqual(self.sent(), before + list(sends))
        self.assertEqual(self.receipts(), receipts)
        self.assertTrue(self.stage.exists())
        self.assertFalse(self.journal.exists())
        self.assertNotEqual(self.run_printed(held[0].stderr, "--resend").returncode, 0)
        self.assertEqual(self.sent(), before + list(sends), "a spent command sent the digest")

    def finished(self):
        self.prepare(True)
        self.assertEqual(self.ingest("saved").returncode, 0)
        self.assertTrue(self.stage.exists())

    def test_two_ids_keep_the_chosen_one(self):
        self.finished()
        self.rows("chunk-first")  # The old fault: one digest, two confirmed sends.
        self.closes("--stored", "chunk-first", marked=True,
                    receipts=[("superseded", "chunk-saved"), ("stored", "chunk-first")])

    def test_two_ids_neither_in_the_store(self):
        self.finished()
        self.rows("chunk-first")
        self.closes("--resend", sends=[f"manual {KEY}"], marked=True,
                    receipts=[("superseded", "chunk-saved"), ("superseded", "chunk-first"), ("stored", "chunk-manual")])

    def test_blank_id(self):
        self.prepare(True)
        self.rows(" ")
        self.closes("--stored", "verified", marked=False, receipts=[("superseded", " "), ("stored", "verified")])

    def test_unreadable_attempt_was_stored(self):
        self.prepare(True)
        self.journal.write_bytes(b'{"attempt":')
        self.closes("--stored", "verified", marked=False, receipts=[("stored", "verified")])

    def test_unreadable_attempt_never_arrived(self):
        self.prepare(True)
        self.journal.write_bytes(b"[]")
        self.journal.chmod(0)
        self.closes("--resend", sends=[f"manual {KEY}"], marked=False, receipts=[("stored", "chunk-manual")])

    def test_unreadable_attempt_beside_a_receipt(self):
        self.finished()
        self.journal.write_bytes(b"")
        self.closes("--stored", "chunk-saved", marked=True, receipts=[("stored", "chunk-saved")])

    def test_attempt_names_another_id(self):
        self.finished()
        self.journal.write_bytes(self.attempt(chunk_id="chunk-other"))
        self.closes("--stored", "chunk-saved", marked=True, receipts=[("stored", "chunk-saved")])

    def test_open_attempt_beside_a_receipt(self):
        self.finished()
        self.journal.write_bytes(self.attempt())
        self.closes("--stored", "chunk-saved", marked=True, receipts=[("stored", "chunk-saved")])

    def test_old_command_cannot_decide_new_evidence(self):
        self.finished()
        self.rows("chunk-first")
        old = self.ingest("retry").stderr
        self.rows("chunk-third")
        rows = self.state.read_bytes()
        self.assertNotEqual(self.run_printed(old, "--resend").returncode, 0)
        self.assertEqual(self.state.read_bytes(), rows)
        self.closes("--stored", "chunk-third", marked=True, receipts=[
            ("superseded", "chunk-saved"), ("superseded", "chunk-first"), ("stored", "chunk-third")])

    def test_rows_without_an_id(self):
        self.prepare(True)
        self.state.write_text(json.dumps(dict(record=KEY, status="stored")) + "\n")
        self.rows(None)
        self.closes("--resend", sends=[f"manual {KEY}"], marked=False,
                    receipts=[("superseded", None), ("superseded", None), ("stored", "chunk-manual")])

    def killed_decision(self, *action):
        """The receipt and a readable attempt disagree. The decision dies right after the receipts change."""
        self.finished()
        self.journal.write_bytes(self.attempt(chunk_id="chunk-other"))
        held = self.ingest("retry").stderr
        (self.root / "kill.py").write_text(KILL)
        python = self.root / "python3"
        plain = python.read_text()
        python.write_text(
            '#!/bin/sh\nfor arg in "$@"; do\n'
            '  case "$arg" in */digest_writer.py) WRITER="$arg" exec "$FIXTURE_PYTHON" -I -S -B '
            '"$HOME/kill.py" "$@" ;; esac\ndone\nexec "$FIXTURE_PYTHON" -S "$@"\n')
        self.assertEqual(self.run_printed(held, *action).returncode, 75)
        self.assertIn(("superseded", "chunk-saved"), self.receipts(), "the decision died too early")
        self.assertTrue(self.journal.exists(), "the decision died too late")
        python.write_text(plain)
        after = self.ingest("after")
        self.assertEqual(after.returncode, 75, "a killed decision left no hold: " + after.stderr)

    def test_killed_resend_still_holds(self):
        self.killed_decision("--resend")
        self.closes("--resend", sends=[f"manual {KEY}"], marked=False,
                    receipts=[("superseded", "chunk-saved"), ("stored", "chunk-manual")])

    def test_killed_stored_still_holds(self):
        self.killed_decision("--stored", "chunk-other")
        self.closes("--stored", "chunk-other", marked=True,
                    receipts=[("superseded", "chunk-saved"), ("stored", "chunk-other")])

    def refused_elsewhere(self, change, *action):
        """The same broken evidence under another name is not what the command was printed for."""
        self.prepare(True)
        self.journal.write_bytes(b"")
        command = self.command_in(self.ingest("retry").stderr)
        run, digest = change()
        (run / "digest.md").write_bytes(digest)
        broken = run / f".brainlayer-digest-{hashlib.sha256(digest).hexdigest()}.json"
        broken.write_bytes(b"")
        result = subprocess.run([*command[:2], str(run), command[3], *action], cwd=self.root,
                                env=dict(self.env, ATTEMPT="manual"), capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 75, "a command decided another digest: " + result.stderr)
        self.assertIn("stale decision", result.stderr)
        self.assertEqual(self.sent(), [])
        self.assertNotIn("human-digest:", "".join(rows.read_text() for rows in self.root.glob("*/" + self.state.name)))
        self.assertEqual(broken.read_bytes(), b"")

    def new_version(self):
        return self.run_dir, b"Another version\n"

    def next_run(self):
        run = self.root / "fixture-2026-01-03"
        run.mkdir()
        return run, DIGEST

    def test_stored_for_another_version(self):
        self.refused_elsewhere(self.new_version, "--stored", "verified")

    def test_resend_for_another_version(self):
        self.refused_elsewhere(self.new_version, "--resend")

    def test_stored_for_another_run(self):
        self.refused_elsewhere(self.next_run, "--stored", "verified")


if __name__ == "__main__":
    unittest.main()
