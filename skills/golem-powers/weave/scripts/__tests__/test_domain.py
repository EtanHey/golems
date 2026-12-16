"""Synthetic end-to-end selector and exact discovery contracts."""
import gzip
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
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

    def rows(self, name="domain-units.jsonl"):
        return list(map(json.loads, (self.out / name).read_text().splitlines()))

    def shell(self, command):
        self.c.mkdir(parents=True, exist_ok=True)
        self.write(self.x / "shell.jsonl", dict(type="response_item", timestamp=END, payload=dict(
            type="function_call", name="shell", arguments=json.dumps(dict(command=command)))))
        self.select()

    def test_b1_shell_wrappers(self):
        for command in (["bash", "-lc", "demo build"], "sh -c 'demo build'",
                        'zsh -lc "env A=1 demo build"', "cd /work && demo build",
                        "VAR=1 demo build", "env FOO=1 BAR=2 demo build"):
            with self.subTest(command=command):
                self.shell(command)
                self.assertEqual([u["reasons"] for u in self.rows()], [["build"]])

    def test_b1_multiple_operations_and_result(self):
        self.x.mkdir(parents=True)
        self.write(self.c / "multi.jsonl", dict(type="tool_use", timestamp=START, id="multi", name="Bash",
                   input=dict(command="false||demo build;demo publish | tee log")),
                   dict(type="tool_result", timestamp=END, tool_use_id="multi", is_error=True))
        self.assertEqual(self.select()["admitted"], 1)
        self.assertEqual([(op["name"], op["status"]) for op in self.rows()[0]["operations"]],
                         [("build", "failed"), ("publish", "failed")])

    def test_b1_unexplained_calls(self):
        for command in ("mystery demo publish", ["other", "demo build"], "npx demo build",
                        ["other", "-lc", "run task"], "other 'demo build; echo ok'"):
            with self.subTest(command=command):
                self.shell(command)
                self.assertEqual(self.rows(), [])
                self.assertEqual(self.rows("exclusions.jsonl")[0]["reason"], "adjudicate")
                self.assertEqual(self.rows("exclusions.jsonl")[0]["copies"][0]["adjudicate_lines"], [1])
                self.assertNotIn("demo build", (self.out / "exclusions.jsonl").read_text())
        for command in ("echo demo build", "echo '&&' demo build", "echo 'cd /work && demo build'"):
            self.shell(command)
            self.assertEqual(self.rows("exclusions.jsonl")[0]["reason"], "no_match")

    def assert_adjudicated(self, command):
        self.shell(command)
        self.assertEqual(self.rows(), [])
        exclusion, = self.rows("exclusions.jsonl")
        self.assertEqual(exclusion["reason"], "adjudicate")
        self.assertEqual(exclusion["copies"][0]["adjudicate_lines"], [1])

    def test_r2_substitutions(self):
        for command in ('OUT="$(demo build 2>&1)"', 'echo "$(demo publish)"',
                        'OUT="`demo build`"', 'X="${Y:-$(demo build)}"',
                        'tee log "$(demo publish)"', "diff <(demo build) x",
                        "cat <(demo build)", "tee >(demo publish)"):
            with self.subTest(command=command):
                self.assert_adjudicated(command)
        for literal in ("echo '$(demo build)'", r'echo "\$(demo publish)"', "echo '<(demo build)'"):
            self.shell(literal)
            self.assertEqual(self.rows("exclusions.jsonl")[0]["reason"], "no_match")

    def test_nested_escaped_substitutions(self):
        for command in (r'bash -lc "cd /w && OUT=\$(demo build)"',
                        r'bash -c "echo \$(demo build)"',
                        r'bash -c "OUT=\"\$(demo build)\""',
                        r'sh -c "echo \`demo build\`"'):
            with self.subTest(command=command):
                self.assert_adjudicated(command)
        for literal in (r'echo "\$(demo publish)"', ["bash", "-c", r'echo "\$(demo publish)"']):
            with self.subTest(literal=literal):
                self.shell(literal)
                self.assertEqual(self.rows("exclusions.jsonl")[0]["reason"], "no_match")

    def test_r2_executable_paths(self):
        for command in ("./demo build", "/opt/bin/demo build"):
            with self.subTest(command=command):
                self.shell(command)
                self.assertEqual([u["reasons"] for u in self.rows()], [["build"]])

    def test_r2_stdin_commands(self):
        for command in ('echo "demo build" | bash', r"printf 'demo build\n' | sh",
                        "cat script | /bin/zsh -s", "echo build | xargs demo", "xargs demo build"):
            with self.subTest(command=command):
                self.assert_adjudicated(command)
        self.shell("echo text | bash -c 'demo build'")
        self.assertEqual(self.rows()[0]["reasons"], ["build"])

    def test_r2_background_operator(self):
        for command in ("demo build & demo publish", "demo build&demo publish"):
            with self.subTest(command=command):
                self.shell(command)
                self.assertEqual([u["reasons"] for u in self.rows()], [["build", "publish"]])
        for command in ("echo x >& demo build", "echo x &> demo build", "echo '&' demo build"):
            self.shell(command)
            self.assertEqual(self.rows("exclusions.jsonl")[0]["reason"], "no_match")

    def test_b2_summary(self):
        self.x.mkdir(parents=True)
        self.write(self.c / "meta.jsonl", dict(type="summary", leafUuid="toy", summary="ignored"),
                   dict(type="user", timestamp=START, cwd="/plugin"))
        self.export.write_text(json.dumps(dict(schema_version=1, as_of=END, sessions=[])))
        cov = self.select()
        self.assertEqual(cov["undated_rows"], 1)
        self.assertTrue(cov["valid"] and cov["complete"])
        self.assertEqual(self.rows()[0]["uncertainty"], [])
        self.discover()

    def test_b2_uncertainty_is_local(self):
        self.x.mkdir(parents=True)
        row = dict(type="user", timestamp=START, cwd="/plugin")
        self.write(self.c / "one.jsonl", row, dict(type="user", cwd="/else"))
        self.write(self.c / "two.jsonl", row)
        self.write(self.c / "three.jsonl", dict(type="tool_use", name="old_answers"))
        cov = self.select()
        self.assertEqual(cov["undated_rows"], 2)
        self.assertCountEqual([u["uncertainty"] for u in self.rows()], [["undated_cwd"], []])
        self.assertEqual(self.rows("exclusions.jsonl")[0]["uncertainty"], ["undated_tool_call"])
        self.discover()
        self.assertEqual(json.loads((self.work / "corpus-manifest.json").read_text())["coverage"]["t3"], "unavailable")

    def test_b2_open_tail(self):
        self.x.mkdir(parents=True)
        path = self.c / "live.jsonl"
        self.write(path, dict(type="user", timestamp=START, cwd="/plugin"))
        with path.open("ab") as f:
            f.write(b'{"type":"assistant","message":')
        cov = self.select()
        self.assertEqual((cov["open_tail"], cov["parse_errors"]), (1, 0))
        self.assertEqual(self.rows()[0]["uncertainty"], ["open_tail"])
        self.discover()
        with path.open("ab") as f:
            f.write(b'{},"timestamp":"' + END.encode() + b'"}')
        self.assertEqual(self.select()["open_tail"], 0)
        self.assertEqual(self.rows()[0]["uncertainty"], [])

    def test_gzip_requires_plain_copy(self):
        self.x.mkdir(parents=True)
        self.c.mkdir(parents=True)
        row = dict(type="user", timestamp=END, cwd="/plugin", sessionId="archived")
        with gzip.open(self.c / "source.jsonl.gz", "wt") as f:
            f.write(json.dumps(row) + "\n")
        self.select()
        self.discover(code=2)
        self.assertFalse((self.work / "corpus-manifest.json").exists())
        self.write(self.c / "source.jsonl", row)
        self.select()
        self.discover()
        src = json.loads((self.work / "corpus-manifest.json").read_text())["sessions"][0]["src"]
        self.assertTrue(src.endswith(".jsonl"))

    def test_legacy_skip_and_dangling_edge(self):
        self.x.mkdir(parents=True)
        main, child = self.c / "plain.jsonl", self.c / "plain/subagents/child.jsonl"
        row = dict(type="assistant", sessionId="plain", timestamp=END, message=dict(content="demo build"))
        self.write(main, row)
        self.write(child, dict(row, cwd="/plugin", agentId="toy"))
        for path in (main, child):
            os.utime(path, (time.time() + 60,) * 2)
        self.cli("weave-run.py", "discover", "--hours", "0", "--workdir", self.work)
        legacy = json.loads((self.work / "corpus-manifest.json").read_text())["sessions"]
        self.assertEqual([s["src"] for s in legacy], [str(main)])
        self.export.write_text(json.dumps(dict(schema_version=1, as_of=END, sessions=[
            dict(provider="claude", session_id="plain", tracked=[dict(path="/plugin", start=START, end=END)])])))
        self.assertEqual(self.select()["admitted"], 1)
        self.assertEqual(self.rows("edges.jsonl"), [dict(kind="native", child=self.rows()[0]["unit_id"],
                         parent=self.rows("exclusions.jsonl")[0]["unit_id"])])

    def test_outside_root_is_opaque(self):
        self.x.mkdir(parents=True)
        self.write(self.c / "inside.jsonl", dict(type="user", timestamp=END, cwd="/plugin"))
        self.write(self.home / "outside.jsonl", dict(type="user", timestamp=END, cwd="/plugin"))
        (self.c / "escape.jsonl").symlink_to(self.home / "outside.jsonl")
        cov = self.select()
        self.assertEqual((cov["physical"], cov["admitted"], cov["excluded"]), (2, 1, 1))
        self.assertEqual(self.rows("exclusions.jsonl")[0]["reason"], "outside_root")
        self.assertNotIn(".jsonl", (self.out / "exclusions.jsonl").read_text())
