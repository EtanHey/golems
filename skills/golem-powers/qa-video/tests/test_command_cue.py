from pathlib import Path
import runpy
import unittest


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/debrief.py"))["plan"]


class Cue(unittest.TestCase):
    def test_command_cue(self):
        stamp = "1\n00:00:10,000 --> 00:00:14,000\n"
        for text in ("Here’s a command you can run", "Look at this chart"):
            selection = plan(stamp + text, 2)
            self.assertEqual(selection["frame_count"], 2)
            self.assertEqual(selection["moments"][0]["frame_times_s"], [10, 12])
        self.assertEqual(plan(stamp + "Welcome back", 2)["frame_count"], 0)


if __name__ == "__main__":
    unittest.main()
