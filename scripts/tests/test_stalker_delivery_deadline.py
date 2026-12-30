"""Exercise bounded delivery through the CLI, completion and replay fallback."""
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_stalker_delivery_recovery import DeliveryFixture, KEY
from test_stalker_delivery_interruption import ENTRY

# Parent and child keep stdio open and ignore TERM. The child's event is the
# barrier, so a timeout during startup cannot be mistaken for a passing test.
BLOCK = '''
def block():
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.alarm(20)
    if os.fork() == 0:
        signal.alarm(20)
        (root / "events").write_bytes(b"H")
    signal.pause()
    os._exit(1)
'''


class BoundedDelivery(DeliveryFixture):
    def executable(self, name, source):
        path = self.root / name
        path.write_text(source)
        path.chmod(0o700)
        return str(path)

    def bounded(self, command):
        proc = subprocess.Popen(command, env=self.env, cwd=self.root,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            self.event(b"H")
            try:
                out, err = proc.communicate(timeout=4)
            except subprocess.TimeoutExpired:
                self.fail("delivery exceeded the configured deadline with a live store tree")
            return proc.returncode, out + err
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
            if proc.stdout and not proc.stdout.closed:
                os.write(self.release, b"G")
                proc.communicate(timeout=5)

    def hung_store(self, custom, digest):
        self.prepare(custom)
        if not digest:
            (self.run_dir / "digest.md").unlink()
        self.env.update(STALKER_BRAINLAYER_INGEST_TIMEOUT="2s", ATTEMPT="blocked",
                        STALKER_BRAINLAYER_TIMEOUT_KILL_AFTER="0")
        source = self.store.read_text()
        condition = 'if attempt == "blocked": block()' if digest else 'if os.environ["ATTEMPT"] == "blocked": block()'
        marker = '    if attempt == "lost":' if digest else '    if not key.startswith("human-digest:"):'
        self.store.write_text(source.replace("def store_memory", BLOCK + "\ndef store_memory")
                              .replace(marker, "    " + condition + "\n" + marker))
        code, output = self.bounded(self.command)
        self.assertEqual(code, 124, output)
        self.assertIn("retry", output, "no timeout instructions")
        self.assertFalse(self.stage.exists())
        self.env.pop("STALKER_BRAINLAYER_INGEST_TIMEOUT")
        if digest:
            self.assertFalse(self.replay.exists())
            self.assertNotEqual(self.queue().returncode, 0)
            self.assertNotEqual(self.ingest("retry").returncode, 0)
            self.assertEqual(self.calls(), [f"blocked {KEY}"], "timed-out digest was sent again")
            self.assertFalse(self.replay.exists())
            (self.run_dir / "digest.md").write_bytes(b"independent new version")
        recovered = self.ingest("healthy")
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        self.assertTrue(self.stage.exists())

    def test_custom_digest_timeout(self):
        self.hung_store(True, True)

    def test_batch_digest_timeout(self):
        self.hung_store(False, True)

    def test_custom_before_digest_timeout(self):
        self.hung_store(True, False)

    def test_batch_before_digest_timeout(self):
        self.hung_store(False, False)

    def caller(self, replay):
        self.prepare(True)
        self.executable("node", "#!/bin/sh\nexit 0\n")
        self.executable("ffprobe", "#!/bin/sh\necho 15234\n")
        self.executable("timeout", "#!/bin/sh\nexit 124\n")
        (self.run_dir / ".stage-process.done").touch()
        (self.run_dir / "gems.md").write_text("### [00:01] A synthetic gem\n")
        (self.run_dir / "chat.log").write_text("invented\n")
        (self.run_dir / "video.mp4").write_bytes(b"fixture")
        contract = self.executable("contract", """#!/usr/bin/env python3
import os, signal, sys
from pathlib import Path
root = Path(os.environ["HOME"])
(root / "arguments").write_text(" ".join(sys.argv[1:]))
""" + BLOCK + "\nblock()\n")
        self.env.update(STALKER_CONTRACT_SCRIPT=contract, STALKER_BRAINLAYER_INGEST_TIMEOUT="1s",
                        STALKER_BRAINLAYER_TIMEOUT_KILL_AFTER="0")
        if replay:
            command = [str(ENTRY.parent / "post-stream.sh"), str(self.run_dir),
                       str(self.run_dir / "video.mp4"), str(self.run_dir / "chat.log"), "fixture", "0"]
        else:
            command = ["/bin/bash", "-ec", '''
                SCRIPT_DIR=$1
                OUT_DIR=$2
                CHAT_LOG=$OUT_DIR/chat.log
                source "$SCRIPT_DIR/../lib/stream-helpers.sh"
                source "$SCRIPT_DIR/process/outputs.sh"
                log() { echo "$*"; }
                complete_stream_run
            ''', "fixture", str(ENTRY.parent), str(self.run_dir)]
        code, output = self.bounded(command)
        actual = (self.root / "arguments").read_text()
        if replay:
            self.assertEqual(actual, f"queue-run {self.run_dir} brain_store_timeout")
            self.assertIn("failed to queue unfinished", output)
            self.assertEqual(code, 0, output)  # verifier still owns final post-stream status
        else:
            self.assertEqual(actual, f"ingest-run {self.run_dir}")
            self.assertEqual(code, 124, output)

    def test_standalone_completion(self):
        self.caller(False)

    def test_standalone_real_cli_does_not_strand_store(self):
        self.prepare(True)
        self.executable("node", "#!/bin/sh\nexit 0\n")
        self.env.update(STALKER_BRAINLAYER_INGEST_TIMEOUT="2s", ATTEMPT="blocked")
        (self.run_dir / "gems.md").write_text("### [00:01] A synthetic gem\n")
        (self.run_dir / "chat.log").write_text("invented\n")
        self.store.write_text("""#!/usr/bin/env python3
import os, signal, sys
from pathlib import Path
root = Path(os.environ["HOME"])
sys.stdin.read()
signal.signal(signal.SIGTERM, signal.SIG_IGN)
signal.alarm(10)
with (root / "release").open("rb", buffering=0) as gate:
    (root / "events").write_bytes(b"H")
    gate.read(1)
""")
        try:
            code, output = self.bounded(["/bin/bash", "-ec", '''
                SCRIPT_DIR=$1
                OUT_DIR=$2
                CHAT_LOG=$OUT_DIR/chat.log
                source "$SCRIPT_DIR/../lib/stream-helpers.sh"
                source "$SCRIPT_DIR/process/outputs.sh"
                log() { echo "$*"; }
                complete_stream_run
            ''', "fixture", str(ENTRY.parent), str(self.run_dir)])
            self.assertEqual(code, 124, output)
            self.assertFalse(self.stage.exists())
        finally:
            os.write(self.release, b"G")

    def test_rescored_annotation(self):
        self.prepare(True)
        clips = self.run_dir / "clips"
        clips.mkdir(exist_ok=True)
        (clips / "clip-00m01s.mp4").write_bytes(b"fixture")
        out = clips / "clip-00m01s-annotated.mp4"
        script = self.executable("annotate-clip.sh", """#!/bin/sh
echo called >> calls
echo "$2 $3" > "$4"
test ! -f fail
""")

        def render(score, context):
            (self.run_dir / "gems.md").write_text(
                f"### [00:01] Example\n**Score:** {score}/10 | **Type:** test\n**Context:** {context}\n")
            subprocess.run(["bash", "-ec", '''
                source "$1/process/outputs.sh"
                OUT_DIR=$2
                GEMS_FILE=$2/gems.md
                log() { :; }
                mark_stalker_stage_done() { :; }
                run_clip_stage
            ''', script, str(ENTRY.parent), str(self.run_dir)], cwd=self.root, check=True, timeout=15)

        render(5, "first")
        render(5, "first")
        self.assertEqual((self.root / "calls").read_text(), "called\n")
        original = out.read_bytes()
        (self.root / "fail").touch()
        render(8, "first")
        self.assertEqual(out.read_bytes(), original)
        (self.root / "fail").unlink()
        render(8, "first")
        self.assertIn("8/10", out.read_text())
        render(8, "second")
        self.assertIn("second", out.read_text())
        self.assertEqual((self.root / "calls").read_text(), "called\n" * 4)

    def test_queue_fallback(self):
        self.caller(True)

    def test_morning_watchdog_still_owns_store_group(self):
        self.prepare(True)
        # Run the real morning launcher with local completion and verification.
        # Its existing 15-minute timer kills exactly the spawned group.
        launch = self.root / "stalker-morning-digest.mjs"
        shutil.copyfile(ENTRY.parent / launch.name, launch)
        (self.root / "stalker-run-contract.mjs").write_text(
            "export function stageFailure(s,m){return new Error(m)}\n"
            "export function verifyRunDelivery(){throw new Error('unexpected verification')}\n")
        self.executable(ENTRY.name, '#!/bin/bash\necho $$ > "$HOME/group"\nexec "$ENTRY" "$@"\n')
        self.env.update(ENTRY=str(ENTRY), ATTEMPT="morning")
        self.store.write_text(self.store.read_text().replace(
            "def store_memory", '(root / "adapter-group").write_text(str(os.getpgrp()))\ndef store_memory'))
        runs = self.root / "docs.local/stalker-golem"
        runs.mkdir(parents=True)
        (self.run_dir / ".stage-process.done").touch()
        (self.run_dir / ".stage-scoring.done").touch()
        self.run_dir.rename(runs / self.run_dir.name)
        (self.root / self.run_dir.name).symlink_to(runs / self.run_dir.name)
        driver = self.root / "morning.mjs"
        driver.write_text("""
import {runMorningDigest} from './stalker-morning-digest.mjs';
await runMorningDigest({date: '2026-01-02', repoRoot: process.cwd(), completeImpl: async () => ({}),
  verifyImpl: async () => ({mode:'digest-only', status:'complete', runName:'fixture-2026-01-02',
    brainlayerChunkId:'chunk-morning'})});
""")
        result = subprocess.run([shutil.which("node"), str(driver)], cwd=self.root, env=self.env,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "group").read_text().strip(), (self.root / "adapter-group").read_text(),
                         "store escaped the morning timer's process group")


if __name__ == "__main__":
    unittest.main()
