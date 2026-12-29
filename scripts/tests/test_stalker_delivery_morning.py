"""One held run never stops the other runs of the morning, and the receipt names it."""
import hashlib
import json
import shlex
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_stalker_delivery_interruption import DIGEST, ENTRY
from test_stalker_delivery_holds import HoldFixture
from test_stalker_delivery_recovery import KEY

DATE = "2026-01-02"
FIRST, HELD, THIRD = [f"fixture-{DATE}-{n}" for n in ("010101", "020202", "030303")]
# The real morning launcher and CLI. The contract module needs installed packages,
# so completion and the final check are local stubs that read the real receipt.
CONTRACT = """
import {readFileSync} from 'node:fs';
import {basename, join} from 'node:path';
export const stageFailure = (stage, reason) => Object.assign(new Error(reason), {stage});
export async function verifyRunDelivery(dir) {
  if (basename(dir) === process.env.BREAK) throw stageFailure(9, 'fixture check failed');
  const rows = readFileSync(join(dir, '.brainlayer-store-state.jsonl'), 'utf8').trim().split('\\n').map(JSON.parse);
  const row = rows.find(row => row.record.startsWith('human-digest:') && row.status === 'stored');
  return {mode: 'digest-only', status: 'complete', runName: basename(dir), brainlayerChunkId: row.chunk_id};
}
"""
MORNING = f"""
import {{runMorningDigest}} from './stalker-morning-digest.mjs';
try {{
  await runMorningDigest({{date: '{DATE}', repoRoot: process.cwd(), completeImpl: async () => ({{}})}});
}} catch (error) {{ console.error(error.message); process.exitCode = 1; }}
"""


class MorningHold(HoldFixture):
    def setUp(self):
        super().setUp()
        self.prepare(True)
        # Only the middle run loses its reply. Its store also echoes the digest.
        self.store.write_text(self.store.read_text().replace(
            '    if attempt == "lost":\n',
            f'    if attempt == "lost" and "stream:{HELD}" in tags:\n'
            '        print(kwargs["content"], file=sys.stderr, flush=True)\n'))
        self.runs = self.root / "docs.local/stalker-golem"
        for name in (FIRST, HELD, THIRD):
            (self.runs / name).mkdir(parents=True)
            (self.runs / name / "digest.md").write_bytes(DIGEST)
            for stage in ("process", "scoring"):
                (self.runs / name / f".stage-{stage}.done").touch()
        shutil.copyfile(ENTRY.parent / "stalker-morning-digest.mjs", self.root / "stalker-morning-digest.mjs")
        (self.root / "stalker-run-contract.mjs").write_text(CONTRACT)
        (self.root / "morning.mjs").write_text(MORNING)
        entry = self.root / ENTRY.name
        entry.write_text(f'#!/bin/bash\nexec {shlex.quote(str(ENTRY))} "$@"\n')
        entry.chmod(0o700)

    def morning(self, attempt, **env):
        result = subprocess.run([shutil.which("node"), "morning.mjs"], cwd=self.root,
                                env=dict(self.env, ATTEMPT=attempt, **env), capture_output=True, text=True, timeout=60)
        receipt = self.runs / "LAST-RUN.json"
        self.assertTrue(receipt.exists(), result.stderr)
        return result, json.loads(receipt.read_text())

    def done(self):
        return [name for name in (FIRST, HELD, THIRD) if (self.runs / name / ".stage-brainlayer.done").exists()]

    def test_held_run_does_not_stop_the_others(self):
        first, receipt = self.morning("lost")
        self.assertEqual(self.done(), [FIRST, THIRD], "a held run stopped the later runs")
        self.assertEqual(first.returncode, 1)
        self.assertEqual(receipt["status"], "failed")
        self.assertIn(HELD, receipt["reason"])
        again, repeated = self.morning("again")
        self.assertEqual(again.returncode, 1)
        self.assertEqual(self.done(), [FIRST, THIRD])
        self.assertEqual(self.sent(), [f"lost {KEY}"] * 3, "a second start sent a digest again")
        self.assertEqual(repeated.get("held"), receipt.get("held"))
        closed = self.run_printed(repeated["held"][0]["reason"], "--stored", "verified")
        self.assertEqual(closed.returncode, 0, closed.stderr)
        last, receipt = self.morning("last")
        self.assertEqual(last.returncode, 0, last.stderr)
        self.assertEqual([run["run_name"] for run in receipt["runs"]], [FIRST, HELD, THIRD])
        self.assertNotIn("held", receipt)
        self.assertEqual(len(self.sent()), 3)

    def test_receipt_names_run_hash_and_command(self):
        failed, receipt = self.morning("lost")
        self.assertIn("A single delivery.", failed.stderr)  # The log keeps the store's own output.
        text = json.dumps(receipt)
        self.assertIn("reconcile-digest", text, "the receipt has no command for the hold")
        self.assertNotIn("A single delivery.", text)
        held, = receipt["held"]
        self.assertEqual(held["run_name"], HELD)
        self.assertEqual(held["digest"], KEY.split(":")[1][:12])
        self.assertIn(held["reason"], failed.stderr.splitlines())
        self.assertEqual(self.command_in(held["reason"])[1:3],
                         ["reconcile-digest", str((self.runs / HELD).resolve())])

    def test_echoed_sentences_stay_out_of_the_receipt(self):
        echoed = [f"{start} for run {HELD} quoted by the digest"
                  for start in ("Check BrainLayer or the configured store", "Digest delivery failed")]
        digest = "\n".join(["# Synthetic digest", *echoed, "The end."]).encode()
        (self.runs / HELD / "digest.md").write_bytes(digest)
        failed, receipt = self.morning("lost")
        for line in echoed:
            self.assertIn(line, failed.stderr.splitlines())
        text = json.dumps(receipt)
        self.assertNotIn("quoted by the digest", text, "digest text in the receipt")
        self.assertIn("reconcile-digest", text, "the receipt has no command for the hold")
        held, = receipt["held"]
        self.assertEqual(held["digest"], hashlib.sha256(digest).hexdigest()[:12])
        self.assertEqual(self.command_in(held["reason"])[1:3],
                         ["reconcile-digest", str((self.runs / HELD).resolve())])

    def test_later_failure_keeps_the_hold(self):
        failed, receipt = self.morning("lost", BREAK=THIRD)
        self.assertEqual(failed.returncode, 1)
        self.assertEqual((receipt["stage"], receipt["run_name"]), (9, THIRD))
        self.assertEqual([run["run_name"] for run in receipt["held"]], [HELD])


if __name__ == "__main__":
    unittest.main()
