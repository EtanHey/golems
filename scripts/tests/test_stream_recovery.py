"""Exercise real cleanup with two invented failed segments."""
from pathlib import Path
import runpy
import unittest


class RecoveryTest(unittest.TestCase):
    def test_recovery_intervals_survive_segment_cleanup(self):
        pipeline = runpy.run_path(str(Path(__file__).with_name("process-stream-contract.py")))
        step, = pipeline["capture"](pipeline["ROOT"], "transcription-failure")
        self.assertEqual(step["exit"], 0, step["stderr"])
        files = step["files"]
        self.assertIn("full-audio.wav", files)
        self.assertFalse(any(name.startswith("segment-") for name in files))
        for name in ("transcript.md", "transcription-failures.log"):
            for interval in ("0-30s", "30-60s"):
                self.assertIn(f"full-audio.wav ({interval})", files[name])
            self.assertNotIn("segment-", files[name])


if __name__ == "__main__":
    unittest.main()
