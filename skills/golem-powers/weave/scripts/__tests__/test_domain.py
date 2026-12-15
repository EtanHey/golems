"""Synthetic end-to-end selector and exact discovery contracts."""
import gzip
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
START, END, LATE = "2026-03-31T23:59:59Z", "2026-04-01T00:00:00Z", "2026-04-01T00:00:01Z"


class Domain(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.c, self.x = self.home / ".claude/projects", self.home / ".codex/sessions"
        self.out, self.work = self.home / "out", self.home / "work"
        self.manifest = self.out / "domain-units.jsonl"
        self.config, self.export = self.home / "map", self.home / "export"
        self.config.write_text(json.dumps(dict(schema_version=1, domain="demo", paths=["/demo/repo", "/plugin"],
            aliases=["/legacy"], tools={"old_answers": "answers", "new_answers": "answers"},
            commands={"build": ["demo", "build"], "publish": ["demo", "publish"]})))

    def cli(self, script, *args, code=0):
        p = subprocess.run([sys.executable, SCRIPTS / script, *args], capture_output=True, text=True,
                           env=dict(os.environ, HOME=str(self.home)), timeout=15)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)

    def write(self, path, *records):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in records))

    def select(self, code=0):
        extra = ["--t3-metadata", self.export] if self.export.exists() else []
        self.cli("condense.py", "inventory-census", "--mac", "toy", "--output-dir", self.out,
                 "--claude-root", self.c, "--codex-root", self.x, "--domain", "demo",
                 "--domain-config", self.config, "--as-of", END, *extra, code=code)
        return json.loads((self.out / "coverage.json").read_text())

    def discover(self, code=0):
        self.cli("weave-run.py", "discover", "--workdir", self.work, "--hours", "0",
                 "--domain-manifest", self.manifest, code=code)

    def test_selection(self):
        first = dict(type="user", sessionId="parent", isSidechain=False, timestamp=START, cwd="/else",
                     message=dict(content="secret-body"))
        self.write(self.c / "parent.jsonl", first, dict(first, timestamp=END, cwd="/demo/repo/src"))
        child = self.c / "parent/subagents/agent-one.jsonl"
        self.write(child, dict(first, isSidechain=True, cwd="/plugin", agentId="one"))
        self.write(self.c / "mention.jsonl", dict(first, sessionId="mention", cwd="/demo/repo2",
                   message=dict(content="demo publish")))
        call = dict(type="tool_use", name="Bash", id="call", input=dict(command="demo publish secret-arg"))
        self.write(self.c / "fail.jsonl", dict(first, sessionId="fail", type="assistant", message=dict(content=[call])),
                   dict(type="tool_result", timestamp=END, tool_use_id="call", is_error=True, content="secret-result"))
        for name, tool in [("delegate", None), ("late", None), ("build", "exec_command"), ("fetch", "old_answers")]:
            meta = dict(type="session_meta", timestamp=END, payload=dict(id=name, source="cli", cwd="/else"))
            event = dict(type="response_item", timestamp=END, payload=dict(type="function_call", name=tool,
                         arguments=json.dumps(dict(cmd="demo build secret-arg")), call_id="a"))
            self.write(self.x / (name + ".jsonl"), meta, event)
        self.write(self.x / "archive/mirror.jsonl", *map(json.loads, (self.x / "build.jsonl").read_text().splitlines()))
        self.export.write_text(json.dumps(dict(schema_version=1, as_of=END, sessions=[
            dict(provider="codex", session_id=name, tracked=[dict(path="/legacy", start=start, end=None)],
                 delegate_of=dict(provider="claude", session_id="parent") if name == "delegate" else None)
            for name, start in [("delegate", END), ("late", LATE)]])))
        cov = self.select()
        units = list(map(json.loads, self.manifest.read_text().splitlines()))
        self.assertEqual((cov["physical"], len(units), cov["excluded"], cov["duplicates"]), (9, 6, 2, 1))
        self.assertEqual(sum(g["count"] for g in cov["groups"]), 6)
        by_reason = {u["reasons"][0]: u for u in units}
        self.assertEqual(len(by_reason["build"]["copies"]), 2)
        self.assertEqual(by_reason["publish"]["operations"][0]["status"], "failed")
        self.assertEqual(by_reason["tracked"]["kind"], "delegate")
        self.assertIn("answers", by_reason)
        for u in units:
            self.assertEqual(u["month"], "2026-03" if u["provider"] == "claude" else "2026-04")
        edges = list(map(json.loads, (self.out / "edges.jsonl").read_text().splitlines()))
        self.assertCountEqual([e["kind"] for e in edges], ["native", "delegate"])
        parent = next(u for u in units if u["kind"] == "main" and "cwd" in u["reasons"])
        self.assertEqual({e["parent"] for e in edges}, {parent["unit_id"]})
        self.discover()
        sessions = json.loads((self.work / "corpus-manifest.json").read_text())["sessions"]
        self.assertCountEqual([s["label"] for s in sessions], [u["unit_id"] for u in units])
        self.assertIn(str(child), [s["src"] for s in sessions])
        for path in [*self.out.iterdir(), self.work / "corpus-manifest.json"]:
            self.assertNotRegex(path.read_text(), "secret-|demo publish|demo build")
        self.manifest.write_bytes(b"")
        self.discover(code=2)
        for key in ("schema_version", "as_of"):
            self.manifest.write_text(json.dumps({k: v for k, v in units[0].items() if k != key}) + "\n")
            cov.update(sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest(), admitted=1)
            (self.out / "coverage.json").write_text(json.dumps(cov))
            self.discover(code=2)
        self.assertEqual(self.select()["admitted"], 6)
        self.discover()

    def test_gaps_aliases_and_cutoff(self):
        alias = self.home / "alias"
        alias.symlink_to("/plugin")
        self.x.mkdir(parents=True)
        call = dict(type="tool_use", name="new_answers", timestamp=END)
        self.write(self.c / "symlink.jsonl", dict(call, cwd=str(alias)))
        with gzip.open(self.c / "archive.jsonl.gz", "wt") as f:
            f.write(json.dumps(dict(call, sessionId="archived")) + "\n")
        self.write(self.c / "unknown.jsonl", call)
        self.write(self.c / "future.jsonl", dict(call, timestamp=LATE))
        self.write(self.c / "wrapper.jsonl", dict(call, name="Bash", input=dict(command="echo demo build")))
        cov = self.select()
        self.assertEqual(cov["t3"], "unavailable")
        self.assertFalse(cov["complete"])
        self.assertCountEqual([u["reasons"] for u in map(json.loads, self.manifest.read_text().splitlines())],
                              [["answers"], ["answers"], ["answers", "cwd"]])
        with (self.c / "unknown.jsonl").open("a") as f:
            f.write("{broken\n")
        self.assertEqual(self.select(code=1)["parse_errors"], 1)
        self.discover(code=2)
