import argparse
import io
import json
import runpy
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch


class MutationSignals(unittest.TestCase):
    def test_only_completed_probes_count(self):
        run = runpy.run_path(str(Path(__file__).parents[1] / "ci/pristine-harness.py"))["run_locked"]
        args = argparse.Namespace(action="mutation-proof", shard=None)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "base").mkdir()
            (root / "base/demo").write_text("old")
            mutants = root / "mutants.json"
            mutants.write_text(json.dumps([dict(id="sample", path="demo", target="parser",
                                                old="old", new="new", description="sample")]))
            for before, after, phase in [(0, -9, "mutant"), (-9, 0, "baseline"), (0, 2, None)]:
                results = iter({"case": {"exit": code}} for code in (before, after))
                err = io.StringIO()
                with self.subTest(phase=phase), redirect_stderr(err), redirect_stdout(io.StringIO()), \
                        patch.dict(run.__globals__, SEMANTIC_MUTANTS=mutants, make_base=lambda _: None,
                                   execute=lambda *_: next(results)):
                    params = (args, argparse.ArgumentParser(), [{"id": "case", "target": "parser"}], root)
                    if phase:
                        with self.assertRaises(SystemExit):
                            run(*params)
                        self.assertIn(f"{phase} probe case terminated by signal 9", err.getvalue())
                    else:
                        self.assertEqual(run(*params), 0)


if __name__ == "__main__":
    unittest.main()
