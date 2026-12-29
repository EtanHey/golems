"""Exercise both plan formats against real linked checkouts and a local origin."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
GC = Path(os.environ.get("PLAN_SCRIPT", ROOT / "scripts/worktree-gc.sh"))
REFERENCE = Path(os.environ.get("PLAN_REFERENCE", ROOT / "scripts/worktree-gc.sh"))


class DiskPlan(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / "docs.local"
        scratch.mkdir(exist_ok=True)
        self.home = Path(tempfile.mkdtemp(dir=scratch, prefix="disk-fixture-"))
        self.repo = self.home / "repo"
        self.calls = self.home / "calls"
        db = self.home / "threads.sqlite"
        self.env = dict(PATH=str(self.home) + os.pathsep + os.environ["PATH"],
                        HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1",
                        WORKTREE_GC_LOG_DIR=str(self.home / "logs"),
                        WORKTREE_GC_T3_DB=str(db), CALLS=str(self.calls),
                        REAL_GIT=shutil.which("git"), REAL_SQL=shutil.which("sqlite3"))
        with sqlite3.connect(db) as conn:
            conn.executescript("""
                CREATE TABLE orchestration_v2_projection_threads(thread_id,payload_json,deleted_at);
                CREATE TABLE orchestration_v2_projection_runs(thread_id,status);
                CREATE TABLE orchestration_v2_projection_provider_sessions(thread_id,status);
            """)
        conn.close()
        self.stub("ps", "echo 123")
        self.stub("lsof", r"printf 'p123\nfcwd\nn/outside\n'")
        self.stub("git", '''
case " $* " in
  *" fetch "*) echo fetch >> "$CALLS";;
  *" ls-remote "*) echo default >> "$CALLS";;
esac
exec "$REAL_GIT" "$@"''')
        self.stub("sqlite3", 'echo sql >> "$CALLS"\nexec "$REAL_SQL" "$@"')
        self.stub("du", 'echo size >> "$CALLS"\necho 1')
        self.stub("gh", r'''
import json, os, re, sys
with open(os.environ["CALLS"], "a") as calls:
    print(sys.argv[1], file=calls)
def matches(branch):
    if branch not in ("covered", "closed"):
        return []
    return [dict(number=1, headRefName=branch, headRefOid=os.environ["HEAD_" + branch],
                 state="MERGED" if branch == "covered" else "CLOSED")]
if sys.argv[1] == "api":
    mode = os.getenv("FAIL")
    if mode == "request":
        sys.exit(1)
    query = json.load(sys.stdin)["query"]
    result = {}
    for alias, branch in re.findall(r'(b\d+):pullRequests\(headRefName:"([^"]+)"', query):
        rows = matches(branch)
        result[alias] = dict(totalCount=len(rows), nodes=rows,
                             pageInfo=dict(hasNextPage=False, endCursor=None))
    if mode == "partial":
        result = {}
    print(json.dumps(dict(data=dict(repository=result))))
else:
    branch = sys.argv[sys.argv.index("--head")+1] if "--head" in sys.argv else ""
    print(json.dumps([row for row in matches(branch) if row["state"] == "MERGED"]))
''', "python3")
        self.git(self.home, "init", "-q", "-b", "main", "seed")
        seed = self.home / "seed"
        self.git(seed, "commit", "-qm", "base", "--allow-empty")
        self.git(self.home, "clone", "-q", "seed", "repo")
        url = "https://github.com/fixture/sample"
        self.git(self.repo, "config", f"url.{seed}.insteadOf", url)
        self.git(self.repo, "remote", "set-url", "origin", url)

    def stub(self, name, body, interpreter="sh"):
        path = self.home / name
        path.write_text(f"#!/usr/bin/env {interpreter}\n" + body + "\n")
        path.chmod(0o755)

    def git(self, path, *args):
        return subprocess.check_output(["git", "-C", path, "-c", "user.name=Fixture",
                                        "-c", "user.email=test@example.org", *args],
                                       env=self.env, text=True).strip()

    def tree(self, name, ahead=False):
        path = self.repo / ".worktrees" / name
        self.git(self.repo, "worktree", "add", "-q", "-b", name, path, "origin/main")
        if ahead:
            self.git(path, "commit", "-qm", name, "--allow-empty")
            self.env["HEAD_" + name] = self.git(path, "rev-parse", "HEAD")
        if name != "recent":
            old = time.time() - 86400
            admin = Path(self.git(path, "rev-parse", "--absolute-git-dir"))
            for file in ("commondir", "HEAD", "index", "logs/HEAD", "COMMIT_EDITMSG"):
                if (admin / file).exists():
                    os.utime(admin / file, (old, old))
        return path

    def plan(self, fast=True):
        self.calls.write_text("")
        cmd = [GC if fast else REFERENCE, "--prune-plan", "--repo", self.repo]
        if fast:
            cmd.append("--verdicts-only")
        result = subprocess.run(cmd, env=self.env, text=True, capture_output=True)
        self.assertIn(result.returncode, (0, 3), result.stderr + result.stdout)
        if fast:
            self.assertNotIn("List-only plan TSV", result.stdout)
            calls = self.calls.read_text().splitlines()
            self.assertCountEqual(calls, ["fetch", "default", "pr", "api", "sql"])
        return result.returncode, [line for line in result.stdout.splitlines() if " · dirty=" in line]

    def test_verdicts_and_constant_remote_calls(self):
        self.tree("covered", ahead=True)
        self.assertEqual(self.plan(False), self.plan())
        self.tree("clean")
        self.tree("recent")
        self.tree("closed", ahead=True)
        self.tree("local", ahead=True)
        (self.tree("dirty") / "edit").touch()
        self.tree("missing").rename(self.home / "offline")
        live = self.tree("live")
        with sqlite3.connect(self.env["WORKTREE_GC_T3_DB"]) as conn:
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, NULL)",
                         ("live", json.dumps(dict(worktreePath=str(live)))))
        conn.close()
        expected = self.plan(False)
        actual = self.plan()
        self.assertEqual(expected, actual)
        self.assertEqual(actual[0], 3)
        self.assertEqual({row.split(" · ")[2]: row.split(" · ")[5] for row in actual[1]},
                         dict(clean="REMOVE", covered="REMOVE", dirty="KEEP-dirty",
                              closed="KEEP-unpushed", local="KEEP-unpushed", recent="KEEP-active",
                              live="KEEP-live", missing="KEEP-undetermined"))

    def test_failed_or_incomplete_branch_proof_keeps(self):
        self.tree("covered", ahead=True)
        for failure in ("request", "partial"):
            self.env["FAIL"] = failure
            self.assertIn(" · KEEP-undetermined · ", self.plan()[1][0])


if __name__ == "__main__":
    unittest.main()
