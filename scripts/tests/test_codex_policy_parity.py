"""Compare the shared corpus against the original hooks and their adapter."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


def corpus_rows(corpus, targets):
    rows = {gate: [] for gate in targets}
    for x in corpus:
        if x["target"] not in rows:
            continue
        try:
            p = json.loads(x["input"])
        except json.JSONDecodeError:
            continue  # malformed transport is covered separately
        if isinstance(p, dict) and p.get("tool_name") == "Bash" and isinstance(p.get("tool_input", {}).get("command"), str):
            rows[x["target"]].append(x)
    return rows


class CodexPolicyHookTests(unittest.TestCase):
    def test_tmp_block_parity(self):
        self.check_gate("tmp-block")

    def test_git_guardian_parity(self):
        self.check_gate("git-guardian")

    def check_gate(self, gate):
        from test_codex_policy_hook import CodexPolicyHookTests as Policy, ROOT, TARGETS, run

        corpus = json.loads((ROOT / "scripts/tests/fixtures/pristine-harness/corpus.json").read_text())
        rows = corpus_rows(corpus, TARGETS)
        self.assertEqual(set(rows), {"tmp-block", "git-guardian"})
        counts = {name: len(cases) for name, cases in rows.items()}
        self.assertGreaterEqual(sum(counts.values()), 100)
        for name, count in counts.items():
            self.assertGreater(count, 0, name)
            self.assertEqual(len({row["id"] for row in rows[name]}), count, name)

        spec = importlib.util.spec_from_file_location("pristine_materializer", ROOT / "scripts/ci/pristine-harness.py")
        harness = importlib.util.module_from_spec(spec); spec.loader.exec_module(harness)
        parent = ROOT / "docs.local/codex-hooks-port"
        parent.mkdir(parents=True, exist_ok=True)
        base_env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL") if k in os.environ}

        def compare(batch):
            results = []
            with tempfile.TemporaryDirectory(prefix="parity-", dir=parent) as directory:
                scratch = Path(directory)
                harness.make_fixture(scratch)
                for row in batch:
                    data = harness.materialize(row["input"], scratch)
                    cwd = harness.fixture_cwd(scratch, row["cwd"]) if row.get("cwd") else ROOT
                    p = json.loads(data); p["cwd"] = str(cwd); data = json.dumps(p)
                    env = base_env.copy()
                    env.update(harness.materialize(row.get("env", {}), scratch))
                    env["TMP_BLOCK_LEDGER"] = str(scratch / "ledger.jsonl")
                    original = subprocess.run([sys.executable, str(ROOT / TARGETS[gate])],
                        input=data, capture_output=True, text=True,
                        env=env, cwd=cwd, timeout=8)
                    results.append((row["id"], original.returncode, run(gate, data, cwd=cwd, env=env)))
            return results

        # Alternate rows to spread similar cases across two isolated fixtures.
        # Keep unittest's subtest state on the calling thread.
        cases = rows[gate]
        with ThreadPoolExecutor(max_workers=2) as pool:
            batches = pool.map(compare, (cases[::2], cases[1::2]))
            results = [result for batch in batches for result in batch]
        self.assertCountEqual([case for case, _, _ in results], [row["id"] for row in cases])
        for case, code, proc in results:
            with self.subTest(gate=gate, case=case):
                self.assertIn(code, (0, 2))
                Policy.check(self, proc, code == 2)
        print("Codex parity corpus:", gate, len(results))
