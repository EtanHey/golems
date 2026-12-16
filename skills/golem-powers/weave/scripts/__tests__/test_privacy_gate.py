"""Run the gate as a CLI against isolated, synthetic scanner processes."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "privacy_gate.py"


class PrivacyGateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.tools = self.root / "tools"
        self.tools.mkdir()
        self.index = self.root / "index.json"
        self.index.write_text('{"synthetic": true}')
        self.first = self.root / "one"
        self.first.write_text("garden\n")
        self.second = self.root / "two"
        self.second.write_text("rain\n")
        self.args = [sys.executable, str(CLI), "--root", str(self.root),
                     "--tools", "tools", "--extra-tools", "tools",
                     "--index", "index.json", "--audience", "local-test",
                     str(self.first), str(self.second)]
        residuals = dict.fromkeys(["split-tail", "split-head", "your-prefix", "deep-json"], 0)
        self.clean = {
            "redact-secrets": "total 0 mode scan",
            "redact-gaps": dict(mode="count", files_scanned=2, files_with_hits=0,
                                totals=dict.fromkeys(["url-cred", "bare-secret", "livekit-alpha",
                                                      "jwt-short", "cli-flag"], 0), total=0),
            "livekit-ids": dict(mode="count", files_with_hits=0, ids_total=0,
                                ids_distinct=0, secret_mentions=0),
            "redact-email": dict(mode="count", files_scanned=2, files_with_hits=0,
                                 total=0, distinct=0),
            "residual-count": dict(chunks_scanned=2, matches=residuals,
                                   chunks_with_matches=residuals, split_pairs_chunks=0),
            "shapes": dict(mode="count", shapes=0, files=2, by_shape={}, hits={}),
            "hotvals": dict(hot_values=0, files_with_hits=0, by_kind={}),
        }
        for name, report in self.clean.items():
            self.scanner(name, report)

    def scanner(self, name, report, after=""):
        mode = ["scan" if name == "redact-secrets" else "count"]
        if name == "residual-count":
            mode = []
        if name == "hotvals":
            mode.append(str(self.index))
        if isinstance(report, dict):
            report = repr(report) if name == "residual-count" else json.dumps(report)
        (self.tools / (name + ".py")).write_text(
            "import sys\n"
            f"assert sys.argv[1:] == {mode + [str(self.first), str(self.second)]!r}\n"
            "assert sys.flags.isolated\n"
            f"print({report!r})\n{after}\n")

    def invoke(self, blocked=None, **kwargs):
        result = subprocess.run(self.args, text=True, capture_output=True, timeout=15, **kwargs)
        self.assertEqual(result.returncode, 2 if blocked else 0)
        self.assertEqual(result.stderr, "")
        self.assertNotIn(str(self.root), result.stdout)
        self.assertNotIn("private-sentinel", result.stdout)
        data = json.loads(result.stdout)
        if blocked:
            self.assertEqual(data, {"admitted": False, "blocked": blocked})
        return data

    def test_complete_clean_receipt(self):
        data = self.invoke()
        self.assertTrue(data["admitted"])
        self.assertEqual(set(data["groups"]), set(self.clean) | {"aiza", "widened"})
        self.assertEqual(data["files"], [{"sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                                         for p in (self.first, self.second)])
        self.assertEqual(data["audience"], "local-test")
        self.assertEqual(data["groups"]["widened"], dict(matches=0, exit=1, files=2))
        for name in self.clean:
            code = (self.tools / (name + ".py")).read_bytes()
            self.assertEqual(data["versions"][name], hashlib.sha256(code).hexdigest())

    def test_missing_scanner(self):
        (self.tools / "shapes.py").unlink()
        self.invoke("shapes")

    def test_missing_or_empty_index(self):
        self.index.unlink()
        self.invoke("hotvals")
        self.index.touch()
        self.invoke("hotvals")

    def test_incomplete_or_inconsistent_counts(self):
        clean = self.clean["redact-gaps"]
        for bad in (dict(clean, totals={}), dict(clean, files_scanned=1),
                    dict(clean, total=False), dict(clean, total=0.0),
                    dict(clean, totals={**clean["totals"], "cli-flag": 1}),
                    dict(clean, unexpected=0), '{"total":0',
                    '{"total":1,' + json.dumps(clean)[1:]):
            with self.subTest(case=bad):
                self.scanner("redact-gaps", bad)
                self.invoke("redact-gaps")

    def test_residual_summary_consumes_the_whole_line(self):
        clean = repr(self.clean["residual-count"])
        for bad in (clean + " # private-sentinel", "{'chunks_scanned': 1," + clean[1:]):
            with self.subTest(case=bad):
                self.scanner("residual-count", bad)
                self.invoke("residual-count")

    def test_scan_failure_is_never_final_grep_no_match(self):
        for after in ("sys.exit(1)", "print('private-sentinel', file=sys.stderr)",
                      "print('private-sentinel')"):
            self.scanner("redact-secrets", self.clean["redact-secrets"], after)
            self.invoke("redact-secrets")

    def test_nonzero_subcounts(self):
        for name, field in (("livekit-ids", "secret_mentions"), ("redact-email", "distinct"),
                            ("residual-count", "split_pairs_chunks"), ("shapes", "shapes"),
                            ("hotvals", "files_with_hits")):
            with self.subTest(scanner=name):
                self.scanner(name, {**self.clean[name], field: 1})
                self.invoke(name)
                self.scanner(name, self.clean[name])

    def test_synthetic_shapes(self):
        self.second.write_text("AI" + "za" + "Z" * 35)
        self.invoke("aiza")
        for value in ("-".join("a" * n for n in (8, 4, 4, 4, 12)), "sk_" + "live_" + "z" * 8,
                      "xo" + "xb-" + "a" * 8, "gl" + "pat-" + "a"):
            self.second.write_text(value)
            self.invoke("widened")

    def test_grep_must_confirm_no_matches(self):
        grep = self.root / "grep"
        for status, number in [(0, 0), (1, 2), (2, 0), (1, "invalid")]:
            grep.write_text(f"#!/bin/sh\necho {number}\nexit {status}\n")
            grep.chmod(0o700)
            self.invoke("widened", env={**os.environ, "PATH": str(self.root)})

    def test_changed_input_never_gets_receipt(self):
        self.scanner("hotvals", self.clean["hotvals"],
                     "open(sys.argv[-1], 'w').write('changed')")
        self.invoke("inputs")
