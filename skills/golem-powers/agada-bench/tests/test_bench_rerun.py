import json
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


class Bench(unittest.TestCase):
    def test_repeat_query(self):
        home = scratch()
        (home / "gold").mkdir()
        (home / "phase-0b-corpus").mkdir()
        (home / "gold/architecture.jsonl").write_text('{"query_id":1,"chunk_id":"hit","gold_label":3}\n')
        (home / "phase-0b-corpus/corpus.jsonl").write_text('{"query_id":1,"query_text":"sample"}\n')
        for chunk, expected in [("hit", 1), ("miss", 0)]:
            with subprocess.Popen(
                ["bash", str(SKILL / "scripts/run-agada.sh"), "--domains", "architecture", "--include-low-power"],
                env={"HOME": str(home), "PATH": os.environ["PATH"], "AGADA_ARTIFACT_ROOT": str(home)},
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            ) as proc:
                for line in proc.stdout:
                    if "Append one row per returned chunk to " in line:
                        results = Path(line.split(" to ", 1)[1].strip())
                        with results.open("a") as stream:
                            print(json.dumps(dict(domain="architecture", query_id=1, position=1,
                                                  chunk_id=chunk, provenance="true_hit")), file=stream)
                        break
                output, _ = proc.communicate("\n", timeout=15)
                self.assertEqual(proc.returncode, 0, output)
                summary = Path(output.split(" summary=")[-1].strip())
                self.assertEqual(json.loads(summary.read_text())["overall"]["recall@1_true"], expected)


if __name__ == "__main__":
    unittest.main()
