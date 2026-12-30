import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class Corpus(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / ".codex/sessions"
        self.source.mkdir(parents=True)
        self.findings = self.root / "findings"
        self.findings.mkdir()
        (self.source / "keep.jsonl").write_text("{}\n")

    def cli(self, action, *args, expected=0):
        script = Path(__file__).resolve().parents[1] / "weave-run.py"
        proc = subprocess.run([sys.executable, "-B", script, action, "--workdir", self.root, *args],
                              env={"HOME": str(self.root)}, capture_output=True, text=True)
        self.assertEqual(proc.returncode, expected, proc.stderr + proc.stdout)
        return proc.stdout

    def test_exclude_self(self):
        (self.source / "self.jsonl").write_text("{}\n")
        self.cli("discover", "--exclude-self", "self")
        manifest = json.loads((self.root / "corpus-manifest.json").read_text())
        self.assertEqual([s["label"] for s in manifest["sessions"]], ["codex/keep"])
        self.assertEqual(manifest["deliberate_exclusions"][0]["session_stem"], "self")

    def test_empty_findings_are_done(self):
        self.cli("discover")
        path = self.findings / "codex__keep.jsonl"
        for content in (None, "[]\n"):
            if content is not None:
                path.write_text(content)
            self.assertIn("NEED", self.cli("status", expected=1))
            self.cli("batches")
            self.assertEqual(json.loads((self.root / "batch-manifest.json").read_text())["total_remaining"], 1)
        path.write_text("")
        self.assertIn("codex/keep (0 findings)", self.cli("status"))
        self.cli("batches")
        self.assertEqual(json.loads((self.root / "batch-manifest.json").read_text())["batches"], [])

    def test_non_object_tail(self):
        self.cli("discover")
        path = self.findings / "codex__keep.jsonl"
        content = '{"title":"whole"}\n[]\n'
        path.write_text(content)
        self.assertIn("NEED", self.cli("status", expected=1))
        self.cli("aggregate")
        ledger = json.loads((self.root / "ledger.json").read_text())
        self.assertEqual([r["title"] for r in ledger["findings"]], ["whole"])
        self.assertEqual(ledger["metrics"]["malformed"], 1)
        self.assertEqual(path.read_text(), content)

    def test_partial_tail(self):
        self.cli("discover")
        path = self.findings / "codex__keep.jsonl"
        valid = '{"title":"whole"}\n'
        path.write_text(valid + '{"title":')
        self.cli("status", expected=1)
        self.cli("batches")
        self.assertEqual(json.loads((self.root / "batch-manifest.json").read_text())["total_remaining"], 1)
        self.cli("aggregate")
        self.assertIn("whole", (self.root / "ledger.json").read_text())
        self.assertEqual(path.read_text(), valid + '{"title":')
        path.write_text(valid)
        self.cli("status")

    def test_narrower_manifest(self):
        old = self.source / "old.jsonl"
        old.write_text("{}\n")
        self.cli("discover")
        for label in ("old", "keep"):
            (self.findings / f"codex__{label}.jsonl").write_text(json.dumps({"title": label}))
        old.unlink()
        self.cli("discover")
        self.cli("aggregate")
        ledger = (self.root / "ledger.json").read_text()
        self.assertIn('"keep"', ledger)
        self.assertNotIn('"old"', ledger)
        self.assertIn("rows from sessions outside the present corpus: 1",
                      (self.root / "ACTION-LEDGER.md").read_text())


if __name__ == "__main__":
    unittest.main()
