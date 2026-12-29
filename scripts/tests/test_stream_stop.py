import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class WatcherTest(unittest.TestCase):
    def test_stop_interrupts_poll_and_finishes_cleanup_despite_second_stop(self):
        scratch = ROOT / "docs.local"
        scratch.mkdir(exist_ok=True)
        run = Path(tempfile.mkdtemp(dir=scratch, prefix="offline-"))
        scripts = run / "scripts/stalker"
        scripts.mkdir(parents=True)
        watcher = scripts / "stream-watcher.sh"
        shutil.copyfile(ROOT / "scripts/stalker/stream-watcher.sh", watcher)
        helpers = run / "scripts/lib"
        helpers.mkdir()
        (helpers / "stream-helpers.sh").write_text("""
            stalker_ensure_lurker_bundle() {
                log() {
                    echo "$1"
                    if [ "$1" = "Cleaning up..." ]; then
                        kill -TERM "$$"
                    fi
                }
            }
        """)
        for name, body in [
            ("yt-dlp", "exit 1"),
            ("sleep", 'echo $$ > polling; exec /bin/sleep "$@"'),
        ]:
            path = run / name
            path.write_text("#!/bin/bash\n" + body)
            path.chmod(0o755)
        log = run / "watcher.log"
        with log.open("w") as output:
            proc = subprocess.Popen(
                ["/bin/bash", watcher, "fixture"], cwd=run, start_new_session=True,
                env={"PATH": f"{run}:/usr/bin:/bin", "HOME": str(run)},
                stdout=output, stderr=subprocess.STDOUT,
            )
        try:
            deadline = time.monotonic() + 12
            while not (run / "polling").exists():
                self.assertIsNone(proc.poll(), log.read_text())
                self.assertLess(time.monotonic(), deadline, log.read_text())
                time.sleep(0.05)
            proc.terminate()
            self.assertEqual(proc.wait(timeout=12), 0)
            self.assertIn("Cleanup done.", log.read_text())
            with self.assertRaises(ProcessLookupError):
                os.killpg(proc.pid, 0)
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=12)

    def test_term_stops_recording_and_normal_end_repolls(self):
        scratch = ROOT / "docs.local"
        scratch.mkdir(exist_ok=True)
        run = Path(tempfile.mkdtemp(dir=scratch, prefix="watcher-"))
        scripts = run / "scripts/stalker"
        (scripts / "dist").mkdir(parents=True)
        (scripts / "dist/twitch-chat-lurker.js").touch()
        (run / "scripts/lib").symlink_to(ROOT / "scripts/lib")
        watcher = scripts / "stream-watcher.sh"
        shutil.copyfile(ROOT / "scripts/stalker/stream-watcher.sh", watcher)

        def stub(name, body):
            path = run / name
            path.write_text("#!/bin/bash\n" + body)
            path.chmod(0o755)

        stub("bun", """
            touch "$CHAT_OUTPUT"
            echo '[lurk] Connected to fixture'
            exec /bin/sleep 90
        """)
        stub("yt-dlp", """
            if [ "$1" = --simulate ]; then exit 0; fi
            echo $$ >> starts
            if [ ! -f finished ]; then touch finished; exit 0; fi
            exec /bin/sleep 90
        """)
        stub("sleep", """
            if [ "$1" = 60 ] && [ -f starts ] && [ "$(wc -l < starts)" -ge 2 ]; then
                touch ready
            fi
            exec /bin/sleep "$@"
        """)

        def wait_for(condition):
            deadline = time.monotonic() + 15
            while not condition():
                if time.monotonic() >= deadline:
                    self.fail(log.read_text())
                time.sleep(0.05)

        def group_alive():
            try:
                os.killpg(proc.pid, 0)
                return True
            except ProcessLookupError:
                return False

        log = run / "watcher.log"
        with log.open("w") as output:
            proc = subprocess.Popen(
                ["bash", watcher, "fixture"], cwd=run, start_new_session=True,
                env={"PATH": f"{run}:/usr/bin:/bin", "HOME": str(run)},
                stdout=output, stderr=subprocess.STDOUT,
            )
        try:
            wait_for(lambda: (run / "ready").exists())
            self.assertIn("Recording ended (exit code: 0)", log.read_text())
            proc.terminate()
            starts = run / "starts"
            wait_for(lambda: proc.poll() is not None or len(starts.read_text().splitlines()) > 2)
            self.assertEqual(len(starts.read_text().splitlines()), 2)
            self.assertEqual(proc.returncode, 0)
            wait_for(lambda: not group_alive())
        finally:
            if group_alive():
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=15)


if __name__ == "__main__":
    unittest.main()
