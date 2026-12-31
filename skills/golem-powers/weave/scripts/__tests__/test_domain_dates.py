"""Exercise event-time membership through inventory-census on isolated inputs."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from env_redact import RedactedEnv

CLI = Path(__file__).resolve().parents[1] / "condense.py"
START = "2025-06-01T00:00:00Z"
SWITCH = "2025-07-01T00:00:00Z"
BEFORE = "2025-07-31T23:59:59.999999Z"
BOUND = "2025-08-01T00:00:00Z"
AFTER = "2025-08-01T00:00:00.000001Z"
WINDOW = dict(mac="east", start=START, end=SWITCH)


class DomainDates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.c, self.x = self.home / "c", self.home / "x"
        self.c.mkdir()
        self.x.mkdir()
        self.config = dict(schema_version=1, domain="sample", paths=["/sample"], tools={}, commands={})
        self.sessions = []

    def write(self, name, *rows, codex=False):
        path = (self.x if codex else self.c) / (name + ".jsonl")
        path.write_text("".join(json.dumps({"sessionId": name, **row}) + "\n" for row in rows))

    def select(self, mac="east", code=0):
        out, config, export = self.home / f"out-{mac}", self.home / "config", self.home / "export"
        config.write_text(json.dumps(self.config))
        export.write_text(json.dumps(dict(schema_version=1, as_of=BOUND, sessions=self.sessions)))
        command = [sys.executable, CLI, "inventory-census", "--mac", mac, "--output-dir", out,
                   "--claude-root", self.c, "--codex-root", self.x, "--domain", "sample",
                   "--domain-config", config, "--as-of", BOUND, "--t3-metadata", export]
        result = subprocess.run(command, env=RedactedEnv(dict(os.environ, HOME=str(self.home))),
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        if code:
            self.assertFalse((out / "coverage.json").exists())
            return result.stderr

        def rows(name):
            return list(map(json.loads, (out / name).read_text().splitlines()))

        def indexed(name):
            return {Path(u["copies"][0]["src"]).stem: u for u in rows(name)}

        self.units = indexed("domain-units.jsonl")
        self.excluded = indexed("exclusions.jsonl")
        self.edges = rows("edges.jsonl")
        self.coverage = json.loads((out / "coverage.json").read_text())
        self.assertEqual(self.coverage["physical"],
                         sum(len(u["copies"]) for u in (*self.units.values(), *self.excluded.values())))

    def test_metadata_matches_dated_identity_in_either_order(self):
        dated = dict(type="user", timestamp=START, cwd="/sample")
        for kind, fields in [
            ("custom-title", dict(customTitle="sample")), ("mode", dict(mode="plan")),
            ("atis-latch", dict(atis="x")), ("tools-used", dict(tools=["fetch"])),
            ("last-prompt", dict(lastPrompt="sample", leafUuid="a")),
            ("cost-state", dict(modelUsage={}, totalDuration=20)),
            ("api-request-route", dict(provider="test")),
        ]:
            self.write(kind, dict(type=kind, **fields), dated, dict(type=kind, **fields))
        self.select()
        self.assertEqual(self.coverage["undated_rows"], 14)
        self.assertEqual(self.coverage["uncertain_units"], 0)
        self.assertTrue(self.coverage["complete"])

    def check_metadata_pair(self, **change):
        dated = dict(type="user", timestamp=START, cwd="/sample")
        meta = dict(type="mode", mode="plan")
        self.write("clean", dated, meta)
        self.write("held", dated, meta, dict(meta, **change))
        self.select()
        self.assertEqual({k: u["uncertainty"] for k, u in self.units.items()},
                         {"clean": [], "held": ["undated_identity"]})

    def test_metadata_other_session(self):
        self.check_metadata_pair(sessionId="other")

    def test_metadata_unknown_type(self):
        self.check_metadata_pair(type="unknown")

    def test_metadata_with_call(self):
        self.check_metadata_pair(message=dict(content=[dict(type="tool_use", name="fetch", input={})]))

    def check_blob(self, *tail):
        dated = dict(type="user", timestamp=START, cwd="/sample")
        blob = dict(type="api-request-blob", message=dict(content="sample"))
        self.write("bounded", dated, blob, blob, dict(dated, timestamp=BEFORE))
        self.write("probe", dated, blob, *tail)
        self.select()
        self.assertEqual({k: u["uncertainty"] for k, u in self.units.items()},
                         {"bounded": [], "probe": ["undated_identity"]})

    def test_blob_before_next_dated_row(self):
        self.check_blob(dict(type="user", timestamp=AFTER))

    def test_blob_at_exclusive_cutoff(self):
        self.check_blob(dict(type="user", timestamp=BOUND), dict(type="user", timestamp=BEFORE))

    def test_blob_trailing(self):
        self.check_blob()

    def test_blob_next_session_differs(self):
        self.check_blob(dict(type="user", timestamp=BEFORE, sessionId="other"),
                        dict(type="user", timestamp=BEFORE))

    def test_undated_rows_cannot_supply_identity_or_cross_files(self):
        meta = dict(type="mode", mode="plan")
        self.write("alone", meta)
        self.write("other", dict(type="user", timestamp=START, cwd="/sample"),
                   dict(type="api-request-blob", message=dict(content="sample")))
        self.write("z-mirror", dict(type="user", timestamp=BEFORE, sessionId="other"))
        self.write("foreign", dict(type="user", timestamp=START, cwd="/sample"), meta, codex=True)
        self.select()
        self.assertEqual(self.excluded["alone"]["uncertainty"], ["undated_identity"])
        self.assertEqual(len(self.units), 2)
        self.assertEqual(self.coverage["duplicates"], 1)
        for unit in self.units.values():
            self.assertEqual(unit["uncertainty"], ["undated_identity"])

    def test_exclusive_cutoff(self):
        for name, stamp in [("before", BEFORE), ("at", BOUND), ("after", AFTER),
                            ("same", "2025-07-31T19:00:00-05:00"),
                            ("offset", "2025-08-01T01:59:59.999999+02:00")]:
            self.write(name, dict(type="user", timestamp=stamp, cwd="/sample"))
        self.sessions = [dict(provider="claude", session_id="at",
                              tracked=[dict(path="/sample", start=START)])]
        self.select()
        self.assertEqual(sorted(self.units), ["before", "offset"])
        self.assertEqual({u["month"] for u in self.units.values()}, {"2025-07"})
        self.assertEqual(self.units["before"]["started_at"], self.units["offset"]["started_at"])
        self.assertEqual((self.coverage["unmatched"], self.coverage["future_only"]), (1, 1))
        self.assertFalse(self.coverage["complete"])

    def test_untimed_controls(self):
        self.config.update(aliases=["/previous"], tools={"fetch": "answers"})
        self.write("legacy", dict(type="user", timestamp=START, cwd="/previous/sub"))
        self.write("tool", dict(type="tool_use", timestamp=BEFORE, name="fetch"))
        self.write("mention", dict(type="user", timestamp=BEFORE, cwd="/previously",
                                   message=dict(content="fetch /previous")))
        self.select()
        self.assertEqual(sorted(self.units), ["legacy", "tool"])
        self.assertTrue(self.coverage["complete"])

    def test_cutoff_cannot_change_an_earlier_session(self):
        self.config["tools"] = {"fetch": "answers"}
        self.write("partial", dict(type="user", timestamp=START, cwd="/sample"),
                   dict(type="tool_use", timestamp=BOUND, name="fetch"))
        self.write("outside", dict(type="user", timestamp=START),
                   dict(type="user", timestamp=BOUND, cwd="/sample"))
        self.sessions = [dict(provider="claude", session_id="outside",
                              tracked=[dict(path="/sample", start=BOUND)])]
        self.select()
        self.assertEqual(list(self.units), ["partial"])
        unit = self.units["partial"]
        self.assertEqual((unit["reasons"], unit["operations"]), (["cwd"], []))
        self.assertEqual(unit["started_at"], unit["ended_at"])
        self.assertTrue(self.coverage["complete"])

    def test_children_at_cutoff_hold_coverage(self):
        self.write("parent", dict(type="user", timestamp=START, cwd="/sample"))
        self.write("child", dict(type="user", timestamp=BOUND, isSidechain=True,
                                 agentId="a", parentSessionId="parent"))
        self.write("leaf", dict(type="session_meta", timestamp=BOUND, payload=dict(id="leaf")), codex=True)
        # The native edge itself is outside the window. The export still names
        # that child, and independently supplies the delegate edge.
        self.sessions = [dict(provider="claude", session_id="child", agent_id="a"),
                         dict(provider="codex", session_id="leaf",
                              delegate_of=dict(provider="claude", session_id="parent"))]
        self.select()
        self.assertEqual(list(self.units), ["parent"])
        self.assertEqual([edge["kind"] for edge in self.edges], ["delegate"])
        self.assertEqual(self.coverage["unresolved_edge_reasons"], {"missing_child": 1})
        self.assertEqual((self.coverage["unmatched"], self.coverage["future_only"]), (2, 2))
        self.assertFalse(self.coverage["complete"])

    def test_unresolved_paths_hold_coverage(self):
        self.config["aliases"] = [dict(WINDOW, path="/old")]
        self.write("relative", dict(type="user", timestamp=START, cwd="old"))
        self.write("unclear", dict(type="user", timestamp=START, cwd="/old/link/../other"))
        self.write("tracked", dict(type="user", timestamp=START))
        self.sessions = [dict(provider="claude", session_id="tracked",
                              tracked=[dict(path="/old/../sample", start=START)])]
        self.select()
        self.assertEqual(self.units, {})
        self.assertEqual(self.coverage["uncertain_units"], 3)
        self.assertFalse(self.coverage["complete"])
        for row in self.excluded.values():
            self.assertEqual(row["uncertainty"], ["ambiguous_path"])

    def test_path_and_tracking_use_host_and_intersection(self):
        self.config["aliases"] = [dict(WINDOW, path="/old")]
        for name, stamp in [("active", START), ("expired", SWITCH), ("missing", None),
                            ("early", "2025-06-01T01:59:59+02:00")]:
            self.write(name, dict(type="user", timestamp=stamp, cwd="/old/sub"))
        for name, lo, hi in [("joined", START, SWITCH), ("late", SWITCH, None),
                             ("ended", "2025-05-01T00:00:00Z", START)]:
            self.write(name, dict(type="user", timestamp="2025-05-15T00:00:00Z"),
                       dict(type="user", timestamp=BEFORE))
            self.sessions.append(dict(provider="claude", session_id=name,
                                      tracked=[dict(path="/old", start=lo, end=hi)]))
        self.select()
        self.assertEqual({k: u["reasons"] for k, u in self.units.items()},
                         {"active": ["cwd"], "joined": ["tracked"]})
        self.assertEqual(self.excluded["missing"]["reason"], "adjudicate")
        self.assertEqual(self.coverage["uncertain_units"], 1)
        self.assertFalse(self.coverage["complete"])
        self.select("west")
        self.assertEqual(self.units, {})

    def check_timeless_root(self, path):
        for name, stamp in [("inside", START), ("outside", "2025-07-15T00:00:00Z")]:
            self.write(name, dict(type="user", timestamp=stamp, cwd=path))
        for mac in ("east", "west"):
            with self.subTest(mac=mac):
                self.select(mac)
                self.assertEqual(sorted(self.units), ["inside", "outside"])
                self.assertTrue(self.coverage["complete"])

    def test_nested_alias_keeps_timeless_root(self):
        self.config["aliases"] = [dict(WINDOW, path="/sample/legacy")]
        self.check_timeless_root("/sample/legacy/x")

    def test_same_path_alias_keeps_timeless_root(self):
        self.config["aliases"] = [dict(path="/sample", mac="east")]
        self.check_timeless_root("/sample/other")

    def test_timeless_root_uses_configured_spelling(self):
        link = self.home / "project"
        link.symlink_to("/sample")
        self.config.update(paths=[str(link)], aliases=[dict(WINDOW, path=str(link))])
        self.check_timeless_root(str(link / "sub"))

    def test_reassigned_symlink_does_not_rewrite_history(self):
        alias = self.home / "formerly"
        alias.symlink_to("/sample")
        self.config["aliases"] = [dict(WINDOW, path=str(alias))]
        self.write("then", dict(type="user", timestamp=START, cwd=str(alias)))
        self.write("now", dict(type="user", timestamp=SWITCH, cwd=str(alias)))
        self.write("target", dict(type="user", timestamp=START, cwd="/sample"))
        self.select()
        self.assertEqual(sorted(self.units), ["target", "then"])
        self.assertEqual(self.excluded["now"]["reason"], "adjudicate")
        self.assertEqual(self.excluded["now"]["uncertainty"], ["ambiguous_path"])
        self.assertEqual(self.coverage["uncertain_units"], 1)
        self.assertFalse(self.coverage["complete"])

    def test_empty_mac_rejected(self):
        self.assertIn("--mac must not be empty", self.select("", code=2))

    def test_mac_case_mismatch_rejected(self):
        self.config["aliases"] = [dict(WINDOW, path="/old")]
        error = self.select("EAST", code=2)
        self.assertEqual(len(error.splitlines()), 1)
        self.assertIn("EAST", error)
        self.assertIn("east", error)

    def test_mac_padding_rejected(self):
        self.config["aliases"] = [dict(WINDOW, path="/old")]
        for mac in (" east", "east "):
            with self.subTest(mac=mac):
                error = self.select(mac, code=2)
                self.assertEqual(len(error.splitlines()), 1)
                self.assertIn(repr(mac), error)

    def test_rename_and_family(self):
        self.config["tools"] = {"old_fetch": dict(WINDOW, operation="answers"),
                                "fetch": dict(start=SWITCH, operation="answers")}
        self.config["commands"] = {"build": dict(WINDOW, argv=["former", "build"])}
        for name, stamp, tool in [("old", START, "old_fetch"), ("expired", SWITCH, "old_fetch"),
                                  ("new", SWITCH, "fetch"), ("early", START, "fetch"),
                                  ("unknown", None, "old_fetch")]:
            self.write(name, dict(type="tool_use", name=tool, timestamp=stamp))
        for name, stamp in [("build", START), ("stale", SWITCH)]:
            self.write(name, dict(type="tool_use", name="Bash", timestamp=stamp,
                                  input=dict(command="former build")))
        self.write("mention", dict(type="user", timestamp=START, message=dict(content="old_fetch former build")))
        self.write("child", dict(type="user", timestamp=START, isSidechain=True, agentId="a",
                                 parentSessionId="old"))
        self.write("leaf", dict(type="session_meta", timestamp=START, payload=dict(id="leaf")), codex=True)
        self.sessions = [dict(provider="codex", session_id="leaf",
                              delegate_of=dict(provider="claude", session_id="child", agent_id="a"))]
        self.select()
        self.assertEqual({k: u["reasons"] for k, u in self.units.items()},
                         {"old": ["answers"], "new": ["answers"], "build": ["build"],
                          "child": ["descendant"], "leaf": ["descendant"]})
        ids = {u["unit_id"]: k for k, u in self.units.items()}
        self.assertCountEqual([(e["kind"], ids[e["parent"]], ids[e["child"]]) for e in self.edges],
                              [("native", "old", "child"), ("delegate", "child", "leaf")])
        self.assertIn("undated_tool_call", self.excluded["unknown"]["uncertainty"])
        self.assertEqual(self.coverage["uncertain_units"], 1)
        self.select("west")
        self.assertEqual(sorted(self.units), ["new"])

    def test_invalid_scope_never_becomes_global(self):
        for spec in (dict(start=SWITCH, end=START), dict(start=START, end=START),
                     dict(mac=""), dict(start=""), dict(mca="east")):
            with self.subTest(spec=spec):
                self.config["aliases"] = [dict(spec, path="/old")]
                self.select(code=1)
