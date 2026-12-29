"""Compare the shared corpus against the original hooks and their adapter."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class CodexPolicyHookTests(unittest.TestCase):
    def test_shared_corpus_parity(self):
        from test_codex_policy_hook import CodexPolicyHookTests as Policy, ROOT, TARGETS, run

        corpus = json.loads((ROOT / "scripts/tests/fixtures/pristine-harness/corpus.json").read_text())
        spec = importlib.util.spec_from_file_location("pristine_materializer", ROOT / "scripts/ci/pristine-harness.py")
        harness = importlib.util.module_from_spec(spec); spec.loader.exec_module(harness)
        counts = {}
        parent = ROOT / "docs.local/codex-hooks-port"
        parent.mkdir(parents=True, exist_ok=True)
        fixture = tempfile.TemporaryDirectory(prefix="parity-", dir=parent)
        self.addCleanup(fixture.cleanup)
        scratch = Path(fixture.name)
        harness.make_fixture(scratch)
        for gate, target in TARGETS.items():
            rows = []
            for x in corpus:
                if x["target"] != gate:
                    continue
                try:
                    p = json.loads(x["input"])
                except json.JSONDecodeError:
                    continue  # malformed transport is covered separately
                if isinstance(p, dict) and p.get("tool_name") == "Bash" and isinstance(p.get("tool_input", {}).get("command"), str):
                    rows.append(x)
            counts[gate] = len(rows)
            for row in rows:
                with self.subTest(gate=gate, case=row["id"]):
                    data = harness.materialize(row["input"], scratch)
                    cwd = harness.fixture_cwd(scratch, row["cwd"]) if row.get("cwd") else ROOT
                    p = json.loads(data); p["cwd"] = str(cwd); data = json.dumps(p)
                    env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL") if k in os.environ}
                    env.update(harness.materialize(row.get("env", {}), scratch))
                    env["TMP_BLOCK_LEDGER"] = str(scratch / "ledger.jsonl")
                    original = subprocess.run([sys.executable, str(ROOT / target)],
                        input=data, capture_output=True, text=True,
                        env=env, cwd=cwd, timeout=8)
                    self.assertIn(original.returncode, (0, 2))
                    Policy.check(self, run(gate, data, cwd=cwd, env=env), original.returncode == 2)
        self.assertGreaterEqual(sum(counts.values()), 100)
        print("Codex parity corpus:", counts)
