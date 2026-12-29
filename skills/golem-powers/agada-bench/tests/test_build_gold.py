import itertools
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class Gold(unittest.TestCase):
    def test_pending_panel(self):
        script = Path(__file__).resolve().parents[1] / "scripts/build-gold.py"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            corpus = root / "phase-0b-corpus"
            grades = root / "phase-1-judgments"
            gold = root / "phase-3-gold"
            corpus.mkdir()
            grades.mkdir()
            pair = dict(query_id="q", chunk_id="c")
            (corpus / "corpus.jsonl").write_text(json.dumps(pair))
            for labels in [(1, 1, 1), (0, 0, 3), *itertools.permutations((0, 1, 3))]:
                with self.subTest(labels=labels):
                    for judge, label in zip("abc", labels):
                        (grades / f"{judge}.jsonl").write_text(json.dumps(dict(pair, label=label)))
                    result = subprocess.run(
                        [sys.executable, "-B", str(script), "--run-dir", directory,
                         "--judges", "a,b,c"], env={}, capture_output=True, text=True)
                    pending = len(set(labels)) > 1
                    self.assertEqual(result.returncode, 2 if pending else 0, result.stderr)
                    self.assertIn(f"unresolved={int(pending)} ", result.stdout)
                    log = (gold / "adjudication-log.md").read_text()
                    self.assertEqual(log.count("qid=q, chunk_id=`c`"), int(pending))
                    row = json.loads((gold / "gold.jsonl").read_text())
                    if pending:
                        self.assertEqual(row["method"], "pending-red-team")
                        if len(set(labels)) == 3:
                            self.assertIsNone(row["gold_label"])
                        else:
                            self.assertEqual(row["gold_label"], 0)
                    else:
                        self.assertEqual(row["gold_label"], 1)


if __name__ == "__main__":
    unittest.main()
