"""Exercise the real probe scheduler and mutation verdict with small fixtures."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("pristine", ROOT / "scripts/ci/pristine-harness.py")
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
CASES = [{"target": "parser", "id": name} for name in ("first", "second")]


class ParallelTests(unittest.TestCase):
    def test_fixed_paths_run_alone_and_pool_is_bounded(self):
        cases = [*CASES, {"id": "home", "target": "launcher"},
                 {"id": "copies", "target": "tmp-block-api", "request": {"seam": "prefixes"}}]
        caller = threading.current_thread()

        def probe(case, *args):
            self.assertEqual(threading.current_thread() is caller, case["id"] in ("home", "copies"))
            return {"exit": 0}

        for cpus, limit in ((None, 1), (2, 2), (16, 4)):
            with patch.object(h.os, "cpu_count", return_value=cpus), patch.object(h, "capture", probe), \
                    patch.object(h, "ThreadPoolExecutor", wraps=ThreadPoolExecutor, create=True) as pool:
                self.assertEqual(list(h.execute(cases, ROOT, ROOT)), [case["id"] for case in cases])
                pool.assert_called_once_with(max_workers=limit)

    def test_overlap_order_and_ledgers(self):
        ready = threading.Barrier(2, timeout=15)
        done = threading.Event()

        def child(argv, input, env, **kwargs):
            Path(env["TMP_BLOCK_LEDGER"]).write_bytes(input)
            ready.wait()
            if input == b"first":
                self.assertTrue(done.wait(15))
            else:
                done.set()
            return h.subprocess.CompletedProcess(argv, 0, input, b"")

        cases = [dict(case, input=case["id"]) for case in CASES]
        with tempfile.TemporaryDirectory() as scratch, patch.object(h.os, "cpu_count", return_value=2), \
                patch.object(h.subprocess, "run", child):
            results = h.execute(cases, ROOT, Path(scratch))
        self.assertEqual(list(results), ["first", "second"])
        for name, row in results.items():
            self.assertEqual(row["files"], {"ledger.jsonl": h.b64(name.encode())})

    def test_late_failure(self):
        for mode in ("escaped", "signal", "raised"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                scratch = Path(directory)
                source = scratch / "base/input"
                source.parent.mkdir()
                source.write_text("old")
                mutants = scratch / "mutants.json"
                mutants.write_text(json.dumps([dict(id="late", description="fixture", target="parser",
                                                    path="input", old="old", new="new")]))
                finished = threading.Event()

                def probe(case, *args, **kwargs):
                    if source.read_text() == "new":
                        if case["id"] == "first":
                            finished.set()
                        else:
                            self.assertTrue(finished.wait(15))
                            if mode == "signal":
                                return {"exit": -9}
                            if mode == "raised":
                                raise ValueError("fixture error")
                    return {"exit": 0}

                args = argparse.Namespace(action="mutation-proof", shard=None)
                with patch.object(h, "make_base"), patch.object(h, "SEMANTIC_MUTANTS", mutants), \
                        patch.object(h, "capture", probe), contextlib.redirect_stderr(io.StringIO()) as err:
                    if mode == "escaped":
                        with self.assertRaises(SystemExit):
                            h.run_locked(args, argparse.ArgumentParser(), CASES, scratch)
                        self.assertIn("semantic mutant escaped: late", err.getvalue())
                    else:
                        with self.assertRaisesRegex(RuntimeError, "second"):
                            h.run_locked(args, argparse.ArgumentParser(), CASES, scratch)
                self.assertEqual(source.read_text(), "old")


if __name__ == "__main__":
    unittest.main()
