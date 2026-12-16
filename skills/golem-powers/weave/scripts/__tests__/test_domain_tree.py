"""End-to-end domain graph selection with synthetic, explicitly rooted sources."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from env_redact import RedactedEnv

CLI = Path(__file__).resolve().parents[1] / "condense.py"
STAMP = "2026-05-02T10:00:00Z"
CUTOFF = "2026-05-02T10:00:00.000001Z"


def key(provider, session, agent=None):
    return hashlib.sha256(json.dumps([provider, session, agent]).encode()).hexdigest()


def codex(name, parent=None, hit=False):
    source = {"subagent": {"thread_spawn": {"parent_thread_id": parent}}} if parent else "cli"
    return dict(type="session_meta", timestamp=STAMP,
                payload=dict(id=name, source=source, cwd="/fixture" if hit else "/other"))


class DomainTree(unittest.TestCase):
    def select(self, files, sessions=(), reverse=False):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            out, config, export = home / "out", home / "config", home / "export"
            config.write_text(json.dumps(dict(schema_version=1, domain="toy", paths=["/fixture"],
                                              tools={}, commands={})))
            export.write_text(json.dumps(dict(schema_version=1, as_of=CUTOFF, sessions=sessions)))
            argv = [sys.executable, CLI, "inventory-census", "--mac", "toy", "--output-dir", out,
                    "--domain", "toy", "--domain-config", config, "--as-of", CUTOFF, "--t3-metadata", export]
            # Discovery sorts absolute paths. Reverse the path order as well as the root arguments.
            for i, (provider, name, row) in enumerate(reversed(files) if reverse else files):
                root = home / f"{i:02d}"
                path = root / name
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps(row) + "\n")
                argv.extend(["--" + provider + "-root", root])
            subprocess.run(argv, env=RedactedEnv(dict(os.environ, HOME=tmp)),
                           capture_output=True, check=True, timeout=15)

            def rows(name):
                return [json.loads(line) for line in (out / name).read_text().splitlines()]

            cov = json.loads((out / "coverage.json").read_text())
            units, edges, excluded = rows("domain-units.jsonl"), rows("edges.jsonl"), rows("exclusions.jsonl")
            self.assertEqual(cov["physical"], len(files))
            self.assertEqual(len(units) + len(excluded) + cov["duplicates"], len(files))
            self.assertEqual(sum(g["count"] for g in cov["groups"]), len(units))
            self.assertEqual(cov["admitted"], len(units))
            self.assertEqual(cov["excluded"], len(excluded))
            return units, edges, excluded, cov

    def test_family_in_both_orders(self):
        files = [
            ("codex", "root.jsonl", codex("root", hit=True)),
            ("codex", "child.jsonl", codex("child", "root")),
            ("codex", "mirror.jsonl", codex("child", "root")),
            ("claude", "leaf.jsonl", dict(type="user", timestamp=STAMP, sessionId="leaf")),
            ("codex", "orphan.jsonl", codex("orphan", "absent", hit=True)),
            ("codex", "other.jsonl", codex("other")),
            ("codex", "other-child.jsonl", codex("other-child", "other")),
        ]
        sessions = [dict(provider="claude", session_id="leaf",
                         delegate_of=dict(provider="codex", session_id="child"))]
        root, child, orphan, absent, other, unrelated = [
            key("codex", name) for name in ("root", "child", "orphan", "absent", "other", "other-child")]
        leaf = key("claude", "leaf")
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                units, edges, excluded, cov = self.select(files, sessions, reverse)
                self.assertEqual((len(units), len(excluded), cov["duplicates"]), (4, 2, 1))
                self.assertCountEqual([u["unit_id"] for u in units], [root, child, leaf, orphan])
                self.assertCountEqual([u["unit_id"] for u in excluded], [other, unrelated])
                by_id = {u["unit_id"]: u for u in units}
                self.assertEqual([by_id[k]["reasons"] for k in (root, child, leaf, orphan)],
                                 [["cwd"], ["descendant"], ["descendant"], ["cwd"]])
                self.assertEqual([by_id[k]["kind"] for k in (root, child, leaf)], ["main", "native", "delegate"])
                self.assertEqual(len(by_id[child]["copies"]), 2)
                self.assertTrue(all(not c["reasons"] for k in (child, leaf) for c in by_id[k]["copies"]))
                self.assertCountEqual(edges, [dict(kind="native", parent=root, child=child),
                                              dict(kind="delegate", parent=child, child=leaf),
                                              dict(kind="native", parent=absent, child=orphan),
                                              dict(kind="native", parent=other, child=unrelated)])
                self.assertIn("missing_parent", by_id[orphan]["uncertainty"])
                self.assertEqual(cov["unresolved_edges"], 1)
                self.assertFalse(cov["complete"])

    def test_direct_orphan_and_unrelated_control(self):
        units, _, excluded, _ = self.select([
            ("codex", "found.jsonl", codex("found", "absent", hit=True)),
            ("codex", "other.jsonl", codex("other")),
        ])
        self.assertEqual([u["unit_id"] for u in units], [key("codex", "found")])
        self.assertEqual([e["unit_id"] for e in excluded], [key("codex", "other")])

    def test_tracking_seeds_shared_session_and_distinct_delegate_edges(self):
        root = dict(type="user", timestamp=STAMP, sessionId="main", isSidechain=False)
        files = [
            ("claude", "main.jsonl", root),
            ("claude", "main/subagents/a.jsonl", dict(root, agentId="a", isSidechain=True)),
            ("codex", "worker.jsonl", codex("worker")),
            ("codex", "direct.jsonl", codex("direct", "worker", hit=True)),
        ]
        main = dict(provider="claude", session_id="main")
        agent = dict(main, agent_id="a")
        sessions = [dict(main, tracked=[dict(path="/fixture", start=STAMP)]),
                    dict(agent, delegate_of=main), dict(provider="codex", session_id="worker", delegate_of=agent)]
        units, edges, excluded, cov = self.select(files, sessions, reverse=True)
        self.assertTrue(cov["complete"])
        self.assertEqual((cov["unresolved_edges"], cov["unmatched"], len(excluded)), (0, 0, 0))
        parent, child = key("claude", "main"), key("claude", "main", "a")
        self.assertCountEqual([(u["unit_id"], u["reasons"]) for u in units],
                              [(parent, ["tracked"]), (child, ["descendant"]),
                               (key("codex", "worker"), ["descendant"]), (key("codex", "direct"), ["cwd"])])
        dual = next(u for u in units if u["unit_id"] == child)
        self.assertEqual((dual["kind"], dual["is_native"]), ("delegate", True))
        self.assertCountEqual(edges, [dict(kind="native", parent=parent, child=child),
                                      dict(kind="delegate", parent=parent, child=child),
                                      dict(kind="delegate", parent=child, child=key("codex", "worker")),
                                      dict(kind="native", parent=key("codex", "worker"), child=key("codex", "direct"))])

    def test_non_spawn_links_and_missing_data_do_not_admit(self):
        root = dict(type="user", timestamp=STAMP, sessionId="main", isSidechain=False)
        files = [
            ("claude", "main.jsonl", dict(root, cwd="/fixture")),
            ("claude", "fork.jsonl", dict(root, sessionId="fork", forkedFromId="main",
                                         parentSessionId="main", isSidechain=True, agentId="f")),
            ("claude", "handoff.jsonl", dict(root, sessionId="handoff", parentSessionId="main")),
            ("claude", "unknown.jsonl", dict(root, sessionId="unknown", isSidechain=True, agentId="u")),
        ]
        sessions = [dict(provider="codex", session_id="absent",
                         delegate_of=dict(provider="claude", session_id="main"))]
        units, edges, excluded, cov = self.select(files, sessions)
        parent = key("claude", "main")
        self.assertEqual([u["unit_id"] for u in units], [parent])
        self.assertCountEqual(edges, [dict(kind="fork", parent=parent, child=key("claude", "fork", "f")),
                                      dict(kind="delegate", parent=parent, child=key("codex", "absent"))])
        unknown = next(e for e in excluded if e["unit_id"] == key("claude", "unknown", "u"))
        self.assertIn("missing_parent_id", unknown["uncertainty"])
        self.assertEqual((cov["complete"], cov["unresolved_edges"], cov["unmatched"]), (False, 1, 1))

    def test_conflicting_native_parents_across_copies_are_unresolved(self):
        units, edges, excluded, cov = self.select([
            ("codex", "one.jsonl", codex("one", hit=True)),
            ("codex", "two.jsonl", codex("two")),
            ("codex", "child.jsonl", codex("child", "one")),
            ("codex", "alternate.jsonl", codex("child", "two")),
        ])
        self.assertEqual([u["unit_id"] for u in units], [key("codex", "one")])
        self.assertEqual(len(edges), 2)
        child = next(e for e in excluded if e["unit_id"] == key("codex", "child"))
        self.assertIn("conflicting_parents", child["uncertainty"])
        self.assertEqual(cov["unresolved_edges"], 2)
        self.assertFalse(cov["complete"])

    def test_cycles_terminate_and_prevent_complete_coverage(self):
        files = [("codex", "a.jsonl", codex("a", "b", hit=True)),
                 ("codex", "b.jsonl", codex("b", "a")),
                 ("codex", "c.jsonl", codex("c", "c"))]
        units, _, excluded, cov = self.select(files)
        self.assertCountEqual([u["unit_id"] for u in units], [key("codex", "a"), key("codex", "b")])
        self.assertEqual([e["unit_id"] for e in excluded], [key("codex", "c")])
        self.assertTrue(all("cyclic_ancestry" in u["uncertainty"] for u in units + excluded))
        self.assertFalse(cov["complete"])
