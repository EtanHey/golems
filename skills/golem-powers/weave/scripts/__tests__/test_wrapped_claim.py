import sys
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SKILL = Path(__file__).resolve().parents[2]


def scratch():
    directory = SKILL.parents[2] / "docs.local" / "skill-tests"
    directory.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=directory))


class WrappedClaim(unittest.TestCase):
    def test_exact_wrapped_copy(self):
        directory = scratch()
        corrections = directory / "corrections.md"
        literal = "47 sessions\nstaged"
        corrections.write_text(f'## §1 — REFUTED\n1. **"{literal}"**\n')
        target = directory / "note.md"
        for text, expected in [(literal, 1), ("different text", 0), (f"~~{literal}~~", 0)]:
            target.write_text(text)
            result = subprocess.run([sys.executable, str(SKILL / "scripts/correction-sweep.py"),
                                     str(corrections), str(directory)], capture_output=True, text=True,
                                    env={"PATH": os.environ["PATH"]})
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
            if expected:
                self.assertIn("note.md [1]", result.stdout)


if __name__ == "__main__":
    unittest.main()
