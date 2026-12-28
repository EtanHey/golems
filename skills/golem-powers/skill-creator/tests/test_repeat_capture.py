import shutil
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SKILL = Path(__file__).resolve().parents[1]


def scratch():
    directory = SKILL.parents[2] / "docs.local" / "skill-tests"
    directory.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=directory))


class Capture(unittest.TestCase):
    def setUp(self):
        self.home = scratch()
        scripts = self.home / "runner/scripts"
        scripts.mkdir(parents=True)
        self.runner = shutil.copy(SKILL / "scripts/live-eval-runner.sh", scripts)
        self.results = self.home / "sample/evals/results"

    def invoke(self, action, *extra):
        subprocess.run(["bash", self.runner, action, "--skill", "sample", "--eval-id", "1", *extra],
                       env={"HOME": str(self.home), "PATH": os.environ["PATH"]}, check=True)

    def test_store_twice(self):
        source = self.home / "output"
        for text in ("first", "second"):
            source.write_text(text)
            self.invoke("store", "--variant", "baseline", "--output", str(source))
        self.assertCountEqual([p.read_text() for p in self.results.glob("*.txt")], ["first", "second"])

    def test_score_twice(self):
        self.invoke("score")
        old = next(self.results.glob("*.json"))
        self.assertIn("PENDING", old.read_text())
        old.write_text('{"baseline_score":1}')
        self.invoke("score")
        self.assertEqual(old.read_text(), '{"baseline_score":1}')
        self.assertEqual(len(list(self.results.glob("*.json"))), 2)


if __name__ == "__main__":
    unittest.main()
