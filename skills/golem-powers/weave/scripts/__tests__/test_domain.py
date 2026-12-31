"""Synthetic end-to-end selector and exact discovery contracts."""
import gzip
import hashlib
import importlib.util
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from env_redact import RedactedEnv

SCRIPTS = Path(__file__).resolve().parents[1]
START, END, LATE = "2026-03-31T23:59:59Z", "2026-04-01T00:00:00Z", "2026-04-01T00:00:01Z"
CUTOFF = "2026-04-01T00:00:00.000001Z"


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

    def cli(self, script, *args, code=0, error="invalid or incomplete domain inventory"):
        p = subprocess.run([sys.executable, SCRIPTS / script, *args], capture_output=True, text=True,
                           env=RedactedEnv(dict(os.environ, HOME=str(self.home))), timeout=15)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        if code == 2 and "--partition" in args:
            self.assertEqual(p.stderr, f"weave-run: {error}\n")
        return p

    def write(self, path, *records):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in records))

    def select(self, code=0):
        extra = ["--t3-metadata", self.export] if self.export.exists() else []
        self.cli("condense.py", "inventory-census", "--mac", "toy", "--output-dir", self.out,
                 "--claude-root", self.c, "--codex-root", self.x, "--domain", "demo",
                 "--domain-config", self.config, "--as-of", CUTOFF, *extra, code=code)
        return json.loads((self.out / "coverage.json").read_text())

    def discover(self, code=0):
        return self.cli("weave-run.py", "discover", "--workdir", self.work, "--hours", "0",
                        "--domain-manifest", self.manifest, "--t3-metadata", self.export,
                        "--domain-config", self.config, code=code)

    def test_domain_rejects_exclude_self(self):
        self.admission_fixture()
        result = self.cli("weave-run.py", "discover", "--workdir", self.work,
                          "--domain-manifest", self.manifest, "--t3-metadata", self.export,
                          "--domain-config", self.config, "--exclude-self", "root", code=2)
        self.assertIn("--exclude-self", result.stderr)
        self.assertFalse((self.work / "corpus-manifest.json").exists())
        self.discover()

    def admission_fixture(self, extra=()):
        self.x.mkdir(parents=True, exist_ok=True)
        row = dict(type="user", timestamp=START, sessionId="primary", cwd="/plugin", isSidechain=False)
        self.write(self.c / "root.jsonl", row)
        self.write(self.c / "child.jsonl", dict(row, sessionId="child", cwd="/other",
                   isSidechain=True, agentId="child", parentSessionId="primary"))
        self.write(self.c / "other.jsonl", dict(row, sessionId="other", cwd="/other"))
        self.export.write_text(json.dumps(dict(schema_version=1, as_of=CUTOFF, sessions=list(extra))))
        return self.select()

    def partition_discover(self, *extra, code=0, pin_args=None, **kwargs):
        path = self.home / "subset.json"
        if pin_args is None:
            pin_args = ("--partition-sha256", hashlib.sha256(path.read_bytes()).hexdigest())
        return self.cli("weave-run.py", "discover", "--workdir", self.work,
                        "--domain-manifest", self.manifest, "--domain-config", self.config,
                        "--partition", path, *extra, *pin_args, code=code, **kwargs)

    def partition_ledger(self, clean, unmeasured=(), *, root_members=()):
        rows = []
        for unit in self.rows():
            name = Path(unit["copies"][0]["src"]).name.split(".")[0]
            bucket = "clean" if name in clean else "unmeasured" if name in unmeasured else "deferred"
            why = {"clean": [], "deferred": ["connected_quarantine"], "unmeasured": ["tracking_only"]}
            family = "root" if name in {"alpha", "beta", "gamma", *root_members} else name
            rows.append(dict(unit=unit["unit_id"], family=family, provider=unit["provider"],
                             kind=unit["kind"], month=unit["month"], bucket=bucket, why=why[bucket]))
        ledger = dict(cutoff=CUTOFF, status="READY", reading_authorized=True,
                      admitted=len(rows), clean=len(clean), unmeasured_inside=len(unmeasured),
                      deferred=len(rows)-len(clean)-len(unmeasured), ledger=rows)
        self.write(self.home / "subset.json", ledger)
        return ledger

    def partition_fixture(self, export=True, extra=()):
        # C1 base. One primary per logical session, including delta's exact mirror.
        self.c.mkdir(parents=True, exist_ok=True)
        for name in ("alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"):
            meta = dict(id=name, source="cli", cwd="/other")
            if name == "beta":
                meta["source"] = dict(subagent=dict(thread_spawn=dict(parent_thread_id="alpha")))
            start = dict(type="session_meta", timestamp=START, payload=meta)
            if name in {"delta", "epsilon", "zeta"}:
                command = {"delta": "demo build", "epsilon": "demo publish", "zeta": "answers"}[name]
                second = dict(type="response_item", timestamp=START, payload=dict(
                    type="function_call", name="new_answers" if name == "zeta" else "exec_command",
                    arguments=json.dumps(dict(cmd=command)), call_id=name))
                end = dict(type="response_item", timestamp=END, payload=dict(
                    type="function_call_output", call_id=name, output="failed" if name == "epsilon" else "ok"))
            else:
                second = dict(type="turn_context", timestamp=START,
                              payload=dict(cwd="/plugin" if name in {"alpha", "beta"} else "/other"))
                end = dict(type="event_msg", timestamp=END, payload=dict(type="task_complete"))
            self.write(self.x / (name + ".jsonl"), start, second, end, *(extra if name == "beta" else ()))
        mirror = self.x / "delta.jsonl.gz"
        mirror.write_bytes(gzip.compress(mirror.with_suffix("").read_bytes()))
        if export:
            self.write(self.export, dict(schema_version=1, as_of=CUTOFF, sessions=[
                dict(provider="codex", session_id="gamma", delegate_of=dict(provider="codex", session_id="alpha"),
                     tracked=[dict(path="/plugin", start=START)]),
                dict(provider="codex", session_id="theta", tracked=[dict(path="/plugin", start=LATE)])]))
        receipt = self.select()
        self.assertEqual(receipt["admitted"], 6 if export else 5)
        return self.partition_ledger(["delta", "epsilon", "zeta"], ["gamma"] if export else [])

    def test_source_exclusions_without_in_window_identity(self):
        self.x.mkdir(parents=True)
        self.write(self.export, dict(schema_version=1, as_of=CUTOFF, sessions=[]))
        keep = dict(type="user", timestamp=START, sessionId="keep", cwd="/plugin", message=dict(content="k"))
        later = dict(keep, timestamp=LATE, sessionId="later", cwd="/other")
        projects = self.c
        for shape in ("single", "gzip_mirror", "two_plain", "leading_undated", "split_session",
                      "undated_id", "child_without_agent", "untyped_child", "future_child",
                      "future_child_mirror", "undated_mirror"):
            self.c = projects / shape
            self.write(self.c / "keep.jsonl", keep)
            path = self.c / "later.jsonl"
            if shape in ("child_without_agent", "untyped_child"):
                self.write(self.c / "parent.jsonl", dict(later, timestamp=START))
                child = dict(later, timestamp=START, isSidechain=True, parentSessionId="later")
                if shape == "untyped_child":
                    child.pop("message")
                self.write(path, child)
            elif shape in ("future_child", "future_child_mirror"):
                path = self.c / "keep" / "subagents" / "agent-kid.jsonl"
                self.write(path, dict(later, sessionId="keep", isSidechain=True, agentId="kid"))
            elif shape in ("leading_undated", "undated_mirror"):
                self.write(path, dict(type="file-history-snapshot"), later)
            elif shape == "undated_id":
                self.write(path, dict(type="summary", sessionId="later"), later)
            elif shape == "split_session":
                self.write(path, dict(later, sessionId="keep"))
            else:
                self.write(path, later)
                if shape == "two_plain":
                    self.write(self.c / "mirror.jsonl", later)
            if shape.endswith("_mirror"):
                path.with_suffix(".jsonl.gz").write_bytes(gzip.compress(path.read_bytes()))
            if shape == "undated_id":
                # A future row cannot vouch for an undated summary's identity.
                self.assertFalse(self.select()["complete"])
                excluded, = self.rows("exclusions.jsonl")
                self.assertEqual(excluded["uncertainty"], ["undated_identity"])
                self.assertEqual(excluded["reason"], "adjudicate")
                continue
            self.assertIs(self.select()["complete"], True)
            for partition in (False, True):
                with self.subTest(shape=shape, partition=partition):
                    if partition:
                        self.partition_ledger(["keep"])
                        self.partition_discover("--t3-metadata", self.export)
                    else:
                        self.discover()
                    manifest = json.loads((self.work / "corpus-manifest.json").read_bytes())
                    self.assertIs(manifest["coverage"]["complete"], True)
                    session, = manifest["sessions"]
                    self.assertEqual(session["src"], str(self.c / "keep.jsonl"))

    def test_untyped_child_uses_explicit_census_root(self):
        self.c = self.home / "custom"
        self.x.mkdir(parents=True)
        self.write(self.export, dict(schema_version=1, as_of=CUTOFF, sessions=[]))
        row = dict(type="compacted", session_id="parent", timestamp=START, cwd="/other")
        self.write(self.c / "parent.jsonl", row)
        self.write(self.c / "child.jsonl", dict(row, is_subagent=True, parentSessionId="parent"))
        self.write(self.c / "keep.jsonl", dict(row, session_id="keep", cwd="/plugin"))
        self.assertIs(self.select()["complete"], True)
        self.partition_ledger(["keep"])
        for partition in (False, True):
            with self.subTest(partition=partition):
                extra = ["--claude-root", self.c]
                if partition:
                    self.partition_discover("--t3-metadata", self.export, code=2)
                    self.partition_discover("--t3-metadata", self.export, *extra)
                else:
                    self.discover(code=2)
                    self.cli("weave-run.py", "discover", "--workdir", self.work, "--domain-manifest",
                             self.manifest, "--t3-metadata", self.export, "--domain-config", self.config, *extra)
                manifest = json.loads((self.work / "corpus-manifest.json").read_bytes())
                self.assertIs(manifest["coverage"]["complete"], True)

    def test_codex_child_flag_cannot_hide_native_session(self):
        self.check_codex_source_exclusion(flag=True)

    def test_codex_subagents_path_cannot_hide_native_session(self):
        self.check_codex_source_exclusion(flag=False)

    def check_codex_source_exclusion(self, *, flag):
        self.write(self.export, dict(schema_version=1, as_of=CUTOFF, sessions=[]))
        self.write(self.c / "keep.jsonl", dict(type="user", timestamp=START, sessionId="keep",
                                              cwd="/plugin", message=dict(content="k")))
        row = dict(type="compacted", timestamp=START, session_id="cx", cwd="/plugin")
        path = self.x / "p" / "subagents" / "cx.jsonl"
        if flag:
            self.write(self.x / "pa.jsonl", dict(type="session_meta", timestamp=START,
                                                payload=dict(id="pa", source="cli", cwd="/plugin")))
            path = self.x / "cx.jsonl"
            row.update(is_subagent=True, parentSessionId="pa")
        self.write(path, row, dict(row, message="more"))
        receipt = self.select()
        self.assertIs(receipt["complete"], True)
        units = self.rows()
        native = hashlib.sha256(json.dumps(["codex", "cx", None]).encode()).hexdigest()
        owner, = [u for u in units if u["unit_id"] == native]
        copy, = owner["copies"]
        self.assertEqual(copy["src"], str(path))
        clean = ["keep", "pa", "cx"] if flag else ["keep", "cx"]
        self.partition_ledger(clean, root_members=["pa", "cx"] if flag else [])
        for partition in (False, True):
            with self.subTest(partition=partition, forged=False):
                if partition:
                    self.partition_discover("--t3-metadata", self.export)
                else:
                    self.discover()
                manifest = json.loads((self.work / "corpus-manifest.json").read_bytes())
                self.assertIs(manifest["coverage"]["complete"], True)
                self.assertIn(str(path), [s["src"] for s in manifest["sessions"]])

        # Rebalance every ledger, leaving only the source/native mismatch.
        units.remove(owner)
        self.write(self.manifest, *units)
        self.write(self.out / "edges.jsonl")
        self.write(self.out / "exclusions.jsonl", dict(unit_id=copy["source_id"], reason="no_match",
                   uncertainty=[], copies=[dict(copy, reasons=[], operations=[])]))
        receipt.update(admitted=len(units), excluded=1, sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest())
        receipt["groups"] = [g for g in receipt["groups"] if g["provider"] != "codex" or g["kind"] != owner["kind"]]
        self.write(self.out / "coverage.json", receipt)
        # Keep the parent deferred so partition family checks cannot mask
        # a source identity error when the child is no longer listed.
        self.partition_ledger(["keep"])
        for partition in (False, True):
            with self.subTest(partition=partition, forged=True):
                if partition:
                    self.partition_discover("--t3-metadata", self.export, code=2)
                else:
                    self.discover(code=2)

    def test_partition_exclusions_allow_out_of_order_timestamps(self):
        self.partition_fixture()
        row = dict(type="user", sessionId="odd", cwd="/other", timestamp=START, message=dict(content="one"))
        for stamps in ((START, LATE, START), (LATE, START, START)):
            with self.subTest(stamps=stamps):
                self.write(self.c / "odd.jsonl", *(dict(row, timestamp=t) for t in stamps))
                receipt = self.select()
                self.assertIs(receipt["complete"], True)
                self.assertEqual(receipt["admitted"], 6)
                self.partition_ledger(["delta", "epsilon", "zeta"], ["gamma"])
                self.partition_discover("--t3-metadata", self.export)
                manifest = json.loads((self.work / "corpus-manifest.json").read_bytes())
                self.assertEqual(len(manifest["sessions"]), 3)

    def test_partition_refuses_rebalanced_edit_after_pinning(self):
        for export in (False, True):
            with self.subTest(export=export):
                self.partition_fixture(export=export)
                pin = hashlib.sha256((self.home / "subset.json").read_bytes()).hexdigest()
                clean = ["alpha", "beta", "delta", "epsilon", "zeta"]
                if export:
                    clean.append("gamma")
                self.partition_ledger(clean)
                args = ("--t3-metadata", self.export) if export else ("--t3", "unavailable")
                self.partition_discover(*args, pin_args=("--partition-sha256", pin), code=2)
                self.assertFalse(self.work.exists())

    def test_partition_requires_pin(self):
        self.partition_fixture()
        for args in ((), ("--partition-sha256",), ("--partition-sha256", "short"),
                     ("--partition-sha256", "g" * 64)):
            with self.subTest(pin_args=args):
                self.partition_discover("--t3-metadata", self.export, pin_args=args, code=2)
                self.assertFalse(self.work.exists())

    def test_partition_requires_exact_ready_status(self):
        ledger = self.partition_fixture(export=False)
        for status in ("hold", "Hold", "HOLD\u200b", "PENDING", "ready", "READY ", None):
            with self.subTest(status=status):
                self.write(self.home / "subset.json", dict(ledger, status=status))
                label = ascii(status) if status is not None else "null"
                self.partition_discover("--t3", "unavailable", code=2,
                                        error=f"partition status must be READY, got {label}")
                self.assertFalse(self.work.exists())

    def test_partition_records_lowercase_pin(self):
        self.partition_fixture(export=False)
        pin = hashlib.sha256((self.home / "subset.json").read_bytes()).hexdigest()
        self.partition_discover("--t3", "unavailable", pin_args=("--partition-sha256", pin.upper()))
        result = json.loads((self.work / "corpus-manifest.json").read_text())
        self.assertEqual(result["coverage"]["partition"]["sha256"], pin)

    def test_partition_requires_authorized_ledger(self):
        ledger = self.partition_fixture(export=False)
        for case, changes in {
            "hold and denied": dict(status="HOLD", reading_authorized=False),
            "hold": dict(status="HOLD"),
            "denied": dict(reading_authorized=False),
            "integer": dict(reading_authorized=1),
            "string": dict(reading_authorized="true"),
            "missing status": {},
            "missing authorization": {},
            "wrong case": dict(Reading_Authorized=True),
        }.items():
            with self.subTest(case=case):
                doc = dict(ledger, **changes)
                if case == "missing status":
                    del doc["status"]
                if case in ("missing authorization", "wrong case"):
                    del doc["reading_authorized"]
                self.write(self.home / "subset.json", doc)
                error = "invalid or incomplete domain inventory"
                if "status" not in doc:
                    error = "partition status must be READY, got missing"
                elif doc["status"] == "HOLD":
                    error = "partition status must be READY, got 'HOLD'"
                self.partition_discover("--t3", "unavailable", code=2, error=error)
                self.assertFalse(self.work.exists())

    def test_partition_refuses_cut_manifest(self):
        ledger = self.partition_fixture()
        keep = {r["unit"] for r in ledger["ledger"] if r["bucket"] == "clean"}
        self.write(self.manifest, *(u for u in self.rows() if u["unit_id"] in keep))
        self.assertIn("invalid or incomplete domain inventory", self.discover(code=2).stderr)
        self.partition_discover("--t3-metadata", self.export, code=2)
        self.assertFalse(self.work.exists())

    def test_partition_primary_events_order_and_restart(self):
        ledger = self.partition_fixture()
        expected = None
        for reverse in (False, True):
            if reverse:
                self.write(self.manifest, *reversed(self.rows()))
                path = self.out / "coverage.json"
                receipt = json.loads(path.read_text())
                self.write(path, dict(receipt, sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest()))
                ledger["ledger"].reverse()
                self.write(self.home / "subset.json", ledger)
            for restart in (False, True):
                with self.subTest(reverse=reverse, restart=restart):
                    self.partition_discover("--t3-metadata", self.export)
                    result = json.loads((self.work / "corpus-manifest.json").read_text())
                    proof = result["coverage"]["partition"]
                    self.assertEqual([proof[k] for k in ("clean", "deferred", "unmeasured_inside", "admitted")],
                                     [3, 2, 1, 6])
                    self.assertEqual(proof["sha256"], hashlib.sha256((self.home / "subset.json").read_bytes()).hexdigest())
                    sessions = result["sessions"]
                    self.assertTrue(all("coverage" not in session for session in sessions))
                    self.assertEqual(sorted(Path(s["src"]).stem for s in sessions), ["delta", "epsilon", "zeta"])
                    self.assertEqual(sum(len(Path(s["src"]).read_bytes().splitlines()) for s in sessions), 9)
                    if expected is None:
                        expected = sessions
                    self.assertEqual(sessions, expected)

    def test_partition_unavailable_is_explicit_and_does_not_change_full_import(self):
        ledger = self.partition_fixture(export=False)
        args = ("--t3", "unavailable")
        self.partition_discover(code=2)
        self.partition_discover(*args, "--t3-metadata", self.export, code=2)
        self.cli("weave-run.py", "discover", "--workdir", self.work, "--domain-manifest", self.manifest,
                 "--domain-config", self.config, *args, code=2)
        self.discover(code=2)
        self.assertFalse(self.work.exists())
        self.partition_discover(*args)
        output = self.work / "corpus-manifest.json"
        original = output.read_bytes()
        result = json.loads(original)
        coverage = result["coverage"]
        self.assertIs(coverage["complete"], False)
        self.assertIsNone(coverage["unmatched"])
        self.assertEqual((coverage["t3"], coverage["tracking_only"]), ("unavailable", "UNMEASURED"))
        self.assertEqual([s["coverage"] for s in result["sessions"]], ["delegated descendants UNMEASURED"] * 3)
        clean = next(r for r in ledger["ledger"] if r["bucket"] == "clean")
        for reason in ("tracking_only", "delegate_only"):
            clean["why"] = [reason]
            self.write(self.home / "subset.json", ledger)
            self.partition_discover(*args, code=2)
        clean["why"] = []
        self.write(self.home / "subset.json", ledger)
        # Even a re-digested manifest cannot introduce tracked membership.
        units = self.rows()
        unit = next(u for u in units if u["unit_id"] == clean["unit"])
        unit["reasons"] = ["tracked"]
        self.write(self.manifest, *units)
        path = self.out / "coverage.json"
        self.write(path, dict(json.loads(path.read_text()), sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest()))
        self.partition_discover(*args, code=2)
        self.assertEqual(output.read_bytes(), original)

    def test_partition_refuses_unexplained_export_even_with_deferred_rows(self):
        self.partition_fixture()
        export = json.loads(self.export.read_text())
        self.partition_discover("--t3", "unavailable", code=2)
        self.partition_discover("--t3-metadata", self.export)
        output = self.work / "corpus-manifest.json"
        original = output.stat().st_ino, output.read_bytes()
        export["sessions"].append(dict(provider="codex", session_id="stray"))
        self.write(self.export, export)
        self.partition_discover("--t3-metadata", self.export, code=2)
        self.assertEqual((output.stat().st_ino, output.read_bytes()), original)

    def test_partition_must_cover_exactly_the_admitted_units(self):
        ledger = self.partition_fixture()
        rows = ledger["ledger"]
        deferred = next(r for r in rows if r["bucket"] == "deferred")
        for case, changes in {
            "missing": dict(ledger=rows[:-1]),
            "duplicate": dict(ledger=rows + [rows[0]]),
            "unexplained": dict(ledger=[dict(r, why=[]) if r == deferred else r for r in rows]),
            "stray": dict(ledger=[dict(rows[0], unit="0"*64), *rows[1:]]),
            "wrong bucket": dict(ledger=[dict(rows[0], bucket="unknown"), *rows[1:]]),
            "cutoff": dict(cutoff=LATE),
            "unbalanced": dict(deferred=0),
            "rebalanced": dict(deferred=1, clean=4),
            "boolean": dict(unmeasured_inside=True),
            "extra admission": dict(admitted=7),
        }.items():
            with self.subTest(case=case):
                self.write(self.home / "subset.json", dict(ledger, **changes))
                self.partition_discover("--t3-metadata", self.export, code=2)
                self.assertFalse(self.work.exists())

    def test_partition_allows_local_claude_tools(self):
        names = ("TaskCreate", "TaskUpdate", "TaskList", "TaskGet", "TaskOutput", "TaskStop",
                 "ListAgents", "mcp__t3-code__send_to_user", "mcp__t3-code__task_status", "mcp__exa__agent_run")
        self.x.mkdir(parents=True)
        self.write(self.c / "primary.jsonl",
                   dict(type="assistant", sessionId="root", timestamp=START, cwd="/plugin",
                        isSidechain=False, message=dict(content=[
                            dict(type="tool_use", name=name, id=name, input={}) for name in names])),
                   dict(type="user", sessionId="root", timestamp=END, message=dict(content=[
                       dict(type="tool_result", tool_use_id=name, content="ok") for name in names])))
        self.select()
        self.partition_ledger(["primary"])
        self.partition_discover("--t3", "unavailable")

    def test_partition_allows_local_codex_tools(self):
        calls = []
        for name in ("mcp__t3-code__send_to_user", "wait_agent", "close_agent"):
            calls.extend([dict(type="response_item", timestamp=END, payload=payload) for payload in (
                dict(type="function_call", name=name, arguments="{}", call_id=name),
                dict(type="function_call_output", call_id=name, output="ok"))])
        self.partition_fixture(export=False, extra=calls)
        self.partition_ledger(["alpha", "beta"])
        self.partition_discover("--t3", "unavailable")

    def test_partition_keeps_unknown_family_tools(self):
        for name in ("SendMessage", "mcp__other__send_to_user", "mcp__other__task_status",
                     "mcp__other__agent_run", "mcp__other__wait_agent", "TaskCreate", "wait_agent_v2"):
            with self.subTest(name=name):
                call = dict(type="response_item", timestamp=END, payload=dict(
                    type="function_call", name=name, arguments="{}", call_id="link"))
                self.partition_fixture(export=False, extra=[call])
                self.partition_ledger(["alpha", "beta"])
                self.partition_discover("--t3", "unavailable", code=2)

    def test_partition_checks_entire_tool_name(self):
        for tool in ("spawn_agent.v2", ".../delegate_task/run", "CreateThreads",
                     "mcp__other__CreateThreads", "agent__Read", "task.Read", "workflow/Read"):
            with self.subTest(tool=tool):
                call = dict(type="response_item", timestamp=END, payload=dict(
                    type="function_call", name=tool, arguments="{}", call_id="link"))
                self.partition_fixture(export=False, extra=[call])
                self.partition_ledger(["alpha", "beta"])
                self.partition_discover("--t3", "unavailable", code=2)

    def test_partition_native_calls_bound_whole_family(self):
        def item(kind, **payload):
            return dict(type="response_item", timestamp=END, payload=dict(type=kind, call_id="link", **payload))

        for tool in ("spawn_agent", "mcp__t3_code__delegate_task", "t3_thread_handoff",
                     "mcp__t3-code__t3_thread_launch", "mcp__t3-code__create_threads",
                     "mcp__t3-code__t3_worktree_handoff", "mcp__t3-code__t3_thread_transfer",
                     "mcp__t3-code__t3_thread_send", "mcp__cmuxlayer__send_to"):
            with self.subTest(tool=tool):
                call = item("function_call", name=tool, arguments="{}")
                self.partition_fixture(export=False, extra=[call])
                # An unresolved call is permitted only when that entire family stays out.
                self.partition_discover("--t3", "unavailable")
                self.partition_ledger(["alpha", "beta"])
                self.partition_discover("--t3", "unavailable", code=2)
                result = item("function_call_output", output=json.dumps({"childThreadId": "absent"}))
                self.partition_fixture(export=False, extra=[call, result])
                self.partition_ledger(["alpha", "beta"])
                self.partition_discover("--t3", "unavailable", code=2)
                # Even if the ledger splits the family, the census edge still binds it.
                ledger = self.partition_ledger(["alpha"])
                for row in ledger["ledger"]:
                    row.update(family=row["unit"])
                self.write(self.home / "subset.json", ledger)
                self.partition_discover("--t3", "unavailable", code=2)
                result["payload"]["output"] = json.dumps({"childThreadId": "delta"})
                self.partition_fixture(export=False, extra=[call, result])
                self.partition_ledger(["alpha", "beta"])
                self.partition_discover("--t3", "unavailable", code=2)
                self.partition_ledger(["alpha", "beta", "delta"])
                self.partition_discover("--t3", "unavailable", code=2)
                self.partition_ledger(["alpha", "beta", "delta"], root_members=["delta"])
                self.partition_discover("--t3", "unavailable")

        for tool in ("exec_command", "other__Read", "other.Read", "other/Read"):
            with self.subTest(tool=tool):
                call = item("function_call", name=tool, arguments=json.dumps({"cmd": "pwd"}))
                self.partition_fixture(export=False, extra=[call])
                self.partition_ledger(["alpha", "beta"])
                self.partition_discover("--t3", "unavailable")

        for tool in ("Task", "Agent", "Workflow", "Read"):
            with self.subTest(tool=tool):
                root = dict(type="assistant", sessionId="root", timestamp=START, cwd="/plugin",
                            isSidechain=False, message=dict(content=[
                                dict(type="tool_use", name=tool, id="fan", input={})]))
                back = dict(type="user", sessionId="root", timestamp=END, toolUseResult=dict(status="ok"),
                            message=dict(content=[dict(type="tool_result", tool_use_id="fan", content="ok")]))
                self.write(self.c / "primary.jsonl", root, back)
                self.select()
                self.partition_ledger(["primary"])
                self.partition_discover("--t3", "unavailable", code=0 if tool == "Read" else 2)

    def test_partition_refuses_ambiguous_results_and_unresolved_parent(self):
        call = dict(type="response_item", timestamp=START, payload=dict(
            type="function_call", name="delegate_task", arguments="{}", call_id="shared"))
        result = dict(type="response_item", timestamp=END, payload=dict(
            type="function_call_output", call_id="shared", output=json.dumps(dict(childThreadId="delta"))))
        unrelated = dict(call, payload=dict(call["payload"], name="other"))
        ambiguous = dict(result, payload=dict(result["payload"], output=json.dumps(
            dict(childThreadId="delta", session_id="absent"))))
        parent = dict(type="turn_context", timestamp=END, payload=dict(parentSessionId="missing"))
        for case, rows in (("reused id", [call, unrelated, result]), ("two returns", [call, result, result]),
                           ("contradictory identity", [call, ambiguous]), ("missing parent", [parent])):
            with self.subTest(case=case):
                self.partition_fixture(export=False, extra=rows)
                self.partition_ledger(["alpha", "beta", "delta"], root_members=["delta"])
                self.partition_discover("--t3", "unavailable", code=2)
                self.assertFalse(self.work.exists())

    def test_partition_unavailable_still_checks_map_and_null_counts(self):
        self.partition_fixture(export=False)
        path = self.out / "coverage.json"
        receipt = json.loads(path.read_text())
        for field in ("unmatched", "future_only", "unexplained"):
            self.write(path, dict(receipt, **{field: 0}))
            self.partition_discover("--t3", "unavailable", code=2)
        self.write(path, receipt)
        self.write(self.config, dict(json.loads(self.config.read_text()), aliases=[]))
        self.partition_discover("--t3", "unavailable", code=2)
        self.assertFalse(self.work.exists())

    def test_partition_claude_agent_and_certified_outside(self):
        self.x.mkdir(parents=True)
        root = dict(type="assistant", sessionId="root", timestamp=START, cwd="/plugin", isSidechain=False,
                    message=dict(content=[dict(type="tool_use", name="Agent", id="spawn", input={})]))
        result = dict(type="user", sessionId="root", timestamp=END, toolUseResult=dict(agentId="worker"),
                      message=dict(content=[dict(type="tool_result", tool_use_id="spawn", content="ok")]))
        self.write(self.c / "root.jsonl", root, result)
        self.write(self.c / "worker.jsonl", dict(type="user", timestamp=END, sessionId="root",
                   isSidechain=True, agentId="worker", parentSessionId="root"))
        self.select()
        self.partition_ledger(["root", "worker"], root_members=["worker"])
        self.partition_discover("--t3", "unavailable")
        result["toolUseResult"] = dict(agentId="outside")
        self.write(self.c / "root.jsonl", root, result)
        self.select()
        self.partition_discover("--t3", "unavailable", code=2)
        self.write(self.c / "outside.jsonl", dict(type="user", timestamp=LATE, sessionId="outside"))
        self.select()
        self.partition_discover("--t3", "unavailable")
        outside, = self.rows("exclusions.jsonl")
        expected = hashlib.sha256(json.dumps(["claude", "outside", None]).encode()).hexdigest()
        self.assertEqual(outside["unit_id"], expected)
        outside["unit_id"] = outside["copies"][0]["source_id"]
        self.write(self.out / "exclusions.jsonl", outside)
        self.partition_discover("--t3", "unavailable", code=2)

    def test_partition_refuses_conflicting_identity_and_open_tail_even_when_deferred(self):
        self.partition_fixture()
        source = self.x / "beta.jsonl"
        mirror = source.with_suffix(".jsonl.gz")
        # A verified extension is a range, even on a deferred unit. An
        # incompatible declaration in that extension still blocks admission.
        mirror.write_bytes(gzip.compress(source.read_bytes() + b'{}\n'))
        self.select()
        self.partition_discover("--t3-metadata", self.export)
        output = self.work / "corpus-manifest.json"
        previous = output.read_bytes()
        conflict = dict(type="event_msg", timestamp=END, session_id="different", payload={})
        mirror.write_bytes(gzip.compress(source.read_bytes() + json.dumps(conflict).encode() + b"\n"))
        self.select()
        self.partition_discover("--t3-metadata", self.export, code=2)
        self.assertEqual(output.read_bytes(), previous)
        mirror.unlink()
        with source.open("ab") as stream:
            stream.write(b'{"type":')
        self.assertEqual(self.select()["open_tail"], 1)
        self.partition_discover("--t3-metadata", self.export, code=2)
        self.assertEqual(output.read_bytes(), previous)

    def test_admission_refuses_available_flag_without_export(self):
        self.x.mkdir(parents=True)
        self.write(self.c / "root.jsonl", dict(type="user", timestamp=START, sessionId="primary",
                                              cwd="/plugin", isSidechain=False))
        receipt = self.select()
        self.assertEqual((receipt["t3"], receipt["unmatched"], receipt["complete"]),
                         ("unavailable", None, False))
        self.discover(code=2)
        receipt.update(t3="available", unmatched=0, complete=True)
        self.write(self.out / "coverage.json", receipt)
        self.cli("weave-run.py", "discover", "--workdir", self.work, "--hours", "0",
                 "--domain-manifest", self.manifest, code=2)
        self.assertIn("invalid or incomplete domain inventory", self.discover(code=2).stderr)
        self.assertFalse(self.work.exists())

    def test_admission_requires_both_census_inputs(self):
        self.admission_fixture()
        args = ("discover", "--workdir", self.work, "--hours", "0", "--domain-manifest", self.manifest)
        for extra in [(), ("--domain-config", self.config), ("--t3-metadata", self.export)]:
            with self.subTest(extra=extra):
                self.cli("weave-run.py", *args, *extra, code=2)
                self.assertFalse(self.work.exists())
        self.discover()

    def test_admission_reconciles_export_and_map(self):
        row = dict(provider="claude", session_id="primary", tracked=[dict(path="/plugin", start=START)])
        self.admission_fixture([row])
        self.discover()
        export = json.loads(self.export.read_text())
        for case, changes in {
            "schema": dict(schema_version=True),
            "cutoff": dict(as_of=LATE),
            "duplicate": dict(sessions=[row, row]),
            "unmatched": dict(sessions=[row, dict(provider="codex", session_id="unjoined")]),
            "missing tracked row": dict(sessions=[]),
            "unrelated folder": dict(sessions=[dict(row, tracked=[dict(path="/plugin2", start=START)])]),
            "unreported delegate": dict(sessions=[dict(row, delegate_of=dict(provider="claude", session_id="other"))]),
        }.items():
            with self.subTest(case=case):
                self.write(self.export, dict(export, **changes))
                result = self.discover(code=2)
                self.assertIn("invalid or incomplete domain inventory", result.stderr)
        self.write(self.export, export)
        config = json.loads(self.config.read_text())
        self.write(self.config, dict(config, aliases=[]))
        self.discover(code=2)
        self.config.write_text(json.dumps(config, sort_keys=True, indent=2))
        self.discover()

    def test_admission_rejects_shortened_tracking_window(self):
        self.admission_fixture([dict(provider="claude", session_id="primary",
                                     tracked=[dict(path="/plugin", start=END)])])
        with (self.c / "root.jsonl").open("a") as source:
            source.write(json.dumps(dict(type="user", timestamp=END, sessionId="primary")) + "\n")
        receipt = self.select()
        self.discover()
        root, child = sorted(self.rows(), key=lambda u: u["is_native"])
        self.assertEqual(root["reasons"], ["cwd", "tracked"])
        self.write(self.manifest, dict(root, ended_at=START, reasons=["cwd"]), child)
        receipt.update(sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest())
        self.write(self.out / "coverage.json", receipt)
        self.discover(code=2)

    def test_admission_checks_tracking_boundaries_on_both_sides(self):
        config = json.loads(self.config.read_text())
        self.write(self.config, dict(config, aliases=[dict(path="/alias", start=START, end=END)]))
        earlier = "2026-03-31T23:59:58Z"
        rows = [dict(provider="claude", session_id="other", tracked=[
                    dict(path="/plugin", start=earlier, end=START),
                    dict(path="/alias/sub", start=END),
                    dict(path="/plugin2", start=START)]),
                dict(provider="claude", session_id="child", agent_id="child",
                     tracked=[dict(path="/alias/sub", start=START)])]
        receipt = self.admission_fixture(rows)
        self.assertEqual(receipt["excluded"], 1)
        self.assertIn(["tracked"], [u["reasons"] for u in self.rows()])
        self.discover()
        # A direct cwd match cannot hide an omitted tracking reason either.
        rows.append(dict(provider="claude", session_id="primary", tracked=[dict(path="/plugin", start=START)]))
        self.write(self.export, dict(schema_version=1, as_of=CUTOFF, sessions=rows))
        self.discover(code=2)

    def test_admission_checks_excluded_archive_window(self):
        self.c.mkdir(parents=True)
        self.x.mkdir(parents=True)
        with gzip.open(self.x / "other.jsonl.gz", "wt") as archive:
            for stamp in (START, LATE):
                row = dict(type="session_meta", payload=dict(id="other", source="cli", timestamp=stamp))
                archive.write(json.dumps(row) + "\n")
        session = dict(provider="codex", session_id="other", tracked=[dict(path="/plugin", start=END)])
        export = dict(schema_version=1, as_of=CUTOFF, sessions=[session])
        self.write(self.export, export)
        self.assertEqual(self.select()["excluded"], 1)
        self.discover()
        session["tracked"][0]["start"] = START
        self.write(self.export, export)
        self.discover(code=2)

    def test_admission_refuses_rebalanced_tracked_exclusion(self):
        receipt = self.admission_fixture([dict(provider="claude", session_id="other",
                                              tracked=[dict(path="/plugin", start=START)])])
        self.assertEqual(receipt["admitted"], 3)
        self.discover()
        output = self.work / "corpus-manifest.json"
        original = output.stat().st_ino, output.read_bytes()
        units = self.rows()
        gone, = [u for u in units if u["reasons"] == ["tracked"]]
        self.write(self.manifest, *(u for u in units if u != gone))
        self.write(self.out / "exclusions.jsonl", dict(unit_id=gone["unit_id"], copies=gone["copies"],
                                                      uncertainty=[], reason="no_match"))
        for group in receipt["groups"]:
            if group["kind"] == "main":
                group["count"] -= 1
        receipt.update(admitted=2, excluded=1, sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest())
        self.write(self.out / "coverage.json", receipt)
        self.discover(code=2)
        self.assertEqual((output.stat().st_ino, output.read_bytes()), original)

    def test_admission_refuses_tracked_id_on_old_exclusion(self):
        self.x.mkdir(parents=True)
        row = dict(type="user", timestamp=START, sessionId="other", cwd="/other", isSidechain=False)
        self.write(self.c / "root.jsonl", dict(row, sessionId="primary", cwd="/plugin"))
        self.write(self.c / "other.jsonl", row, dict(row, timestamp=END))
        self.write(self.c / "old.jsonl", dict(row, sessionId="old", timestamp="2026-03-31T23:59:57Z"))
        self.write(self.export, dict(schema_version=1, as_of=CUTOFF, sessions=[
            dict(provider="claude", session_id="other", tracked=[dict(path="/plugin", start=END)])]))
        receipt = self.select()
        self.assertEqual(receipt["admitted"], 2)
        self.discover()
        root, tracked = sorted(self.rows(), key=lambda u: u["reasons"])
        self.assertEqual(tracked["reasons"], ["tracked"])
        old, = self.rows("exclusions.jsonl")
        # Hide the tracked copy under the old id and give its id a pre-tracking window.
        self.write(self.manifest, root)
        self.write(self.out / "exclusions.jsonl", dict(old, unit_id=tracked["unit_id"]),
                   dict(old, copies=tracked["copies"]))
        group, = receipt["groups"]
        receipt.update(admitted=1, excluded=2, groups=[dict(group, count=1)],
                       sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest())
        self.write(self.out / "coverage.json", receipt)
        self.work = self.home / "forged"
        self.discover(code=2)
        self.assertFalse(self.work.exists())

    def test_admission_refuses_stray_copy_under_tracked_id(self):
        self.admission_fixture([dict(provider="claude", session_id="other",
                                     tracked=[dict(path="/plugin", start=START)])])
        self.write(self.c / "stray.jsonl", dict(type="user", timestamp=START, sessionId="stray",
                                               cwd="/other", isSidechain=False))
        receipt = self.select()
        self.assertEqual(receipt["admitted"], 3)
        self.discover()
        units = self.rows()
        tracked, = [u for u in units if u["reasons"] == ["tracked"]]
        stray, = self.rows("exclusions.jsonl")
        tracked["copies"], stray["copies"] = stray["copies"], tracked["copies"]
        self.write(self.manifest, *units)
        self.write(self.out / "exclusions.jsonl", stray)
        receipt.update(sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest())
        self.write(self.out / "coverage.json", receipt)
        self.work = self.home / "forged"
        self.discover(code=2)
        self.assertFalse(self.work.exists())

    def test_admission_checks_each_export_copy_without_tracking_intervals(self):
        self.c.mkdir(parents=True)
        self.write(self.export, dict(schema_version=1, as_of=CUTOFF, sessions=[
            dict(provider="codex", session_id="other")]))
        row = dict(type="session_meta", payload=dict(session_id="other", timestamp=START, source="cli"))
        future = dict(type="session_meta", payload=dict(id="later", timestamp=LATE))
        self.write(self.x / "other.jsonl", row, future)
        mirror = self.x / "mirror.jsonl"
        self.write(mirror, row, future)
        self.assertEqual(self.select()["duplicates"], 1)
        self.discover()
        excluded, = self.rows("exclusions.jsonl")
        copy, = [c for c in excluded["copies"] if c["src"] == str(mirror)]
        for sid in ("stray", None):
            with self.subTest(sid=sid):
                self.write(mirror, dict(row, payload=dict(row["payload"], session_id=sid)), future)
                copy.update(size=mirror.stat().st_size, mtime=mirror.stat().st_mtime)
                self.write(self.out / "exclusions.jsonl", excluded)
                self.discover(code=2)

    def test_admission_checks_unexported_shared_child_agent(self):
        self.admission_fixture()
        self.discover()
        child = self.c / "child.jsonl"
        row = json.loads(child.read_text())
        for agent in ("different", None):
            with self.subTest(agent=agent):
                self.write(child, dict(row, agentId=agent))
                units = self.rows()
                native, = [u for u in units if u["is_native"]]
                native["copies"][0].update(size=child.stat().st_size, mtime=child.stat().st_mtime)
                self.write(self.manifest, *units)
                receipt = json.loads((self.out / "coverage.json").read_text())
                receipt.update(sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest())
                self.write(self.out / "coverage.json", receipt)
                self.discover(code=2)

    def test_admission_refuses_source_id_fallback(self):
        self.x.mkdir(parents=True)
        self.write(self.export, dict(schema_version=1, as_of=CUTOFF, sessions=[]))
        path = self.c / "unidentified.jsonl"
        self.write(path, dict(type="user", timestamp=START, cwd="/plugin"))
        for source in (path, path.with_suffix(".jsonl.gz")):
            with self.subTest(extension=source.suffix):
                if source != path:
                    source.write_bytes(gzip.compress(path.read_bytes()))
                    path.unlink()
                self.assertTrue(self.select()["complete"])
                unit, = self.rows()
                self.assertEqual(unit["unit_id"], unit["copies"][0]["source_id"])
                self.discover(code=2)
                self.assertFalse(self.work.exists())

    def test_admission_refuses_relabelled_native_child(self):
        receipt = self.admission_fixture()
        self.discover()
        root, child = sorted(self.rows(), key=lambda u: u["is_native"])
        self.assertEqual(child["reasons"], ["descendant"])
        self.write(self.manifest, root, dict(child, is_native=False, kind="main"))
        self.write(self.out / "edges.jsonl")
        main, = [g for g in receipt["groups"] if g["kind"] == "main"]
        receipt.update(groups=[dict(main, count=2)], sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest())
        self.write(self.out / "coverage.json", receipt)
        self.discover(code=2)

    def test_admission_reconciles_ledgers_before_replacing_output(self):
        receipt = self.admission_fixture()
        self.assertTrue(receipt["complete"])
        self.discover()
        output = self.work / "corpus-manifest.json"
        root, child = sorted(self.rows(), key=lambda u: u["is_native"])
        excluded, = self.rows("exclusions.jsonl")
        edge, = self.rows("edges.jsonl")
        for case, changes in {
            "tracking missing": {"unmatched": None},
            "missing export": {"t3": "unavailable"},
            "unmatched despite complete": {"unmatched": 1},
            "physical imbalance": {"physical": 4},
            "balanced phantom": {"physical": 4, "duplicates": 1},
            "incomplete": {"complete": False},
            "outside count without evidence": {"outside_root": 1},
            "unexplained uncertainty": {"uncertain_units": 1},
            "parse error": {"parse_errors": 1},
            "unresolved edge": {"unresolved_edges": 1},
            "unattested tail": {"open_tail": 1},
            "boolean counter": {"unmatched": False},
            "schema": {"schema_version": 2},
            "missing map digest": {"map_sha256": None},
            "missing archive decoder": {"decoders": ["jsonl"]},
            "domain": {"domain": "unrelated"},
            "cutoff": {"as_of": LATE},
            "admitted": {"admitted": 1},
            "groups": {"groups": [dict(receipt["groups"][0], count=2)]},
            "digest": {"sha256": "0" * 64},
        }.items():
            with self.subTest(case=case):
                original = output.stat().st_ino, output.read_bytes()
                (self.out / "coverage.json").write_text(json.dumps(dict(receipt, **changes)))
                self.discover(code=2)
                self.assertEqual((output.stat().st_ino, output.read_bytes()), original)

        for case, unit, negatives, edges in [
            ("wrong month", dict(root, month="2026-04"), [excluded], [edge]),
            ("impossible month", dict(root, month="2026-13"), [excluded], [edge]),
            ("after cutoff", dict(root, ended_at=LATE), [excluded], [edge]),
            ("unit gap", dict(root, uncertainty=["missing_parent"]), [excluded], [edge]),
            ("copy gap", dict(root, copies=[dict(root["copies"][0], uncertainty=["open_tail"])]),
             [excluded], [edge]),
            ("unexplained admission", dict(root, reasons=[]), [excluded], [edge]),
            ("duplicate copy", dict(root, copies=child["copies"]), [excluded], [edge]),
            ("duplicate unit", root, [dict(excluded, unit_id=root["unit_id"])], [edge]),
            ("wrong source", dict(root, copies=[dict(root["copies"][0], source_id="0" * 64)]),
             [excluded], [edge]),
            ("missing exclusion", root, [], [edge]),
            ("outside claim", root, [dict(source_id="0" * 64, reason="outside_root")], [edge]),
            ("uncertain exclusion", root, [dict(excluded, uncertainty=["adjudicate"])], [edge]),
            ("missing parent", root, [excluded], [dict(edge, parent="0" * 64)]),
            ("lost edge", root, [excluded], []),
            ("duplicate edge", root, [excluded], [edge, edge]),
            ("cycle", root, [excluded], [dict(edge, parent=edge["child"])]),
        ]:
            with self.subTest(case=case):
                original = output.stat().st_ino, output.read_bytes()
                self.write(self.manifest, unit, child)
                self.write(self.out / "exclusions.jsonl", *negatives)
                self.write(self.out / "edges.jsonl", *edges)
                digest = hashlib.sha256(self.manifest.read_bytes()).hexdigest()
                rebound = dict(receipt, sha256=digest)
                if case in ("wrong month", "impossible month"):
                    rebound["groups"] = [dict(g, month=unit["month"]) if g["kind"] == "main" else g
                                         for g in receipt["groups"]]
                (self.out / "coverage.json").write_text(json.dumps(rebound))
                result = self.discover(code=2)
                self.assertNotIn("DISCOVERED", result.stdout)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual((output.stat().st_ino, output.read_bytes()), original)

    def test_admission_uses_utc_and_accepts_empty_or_excluded_parent(self):
        self.c.mkdir(parents=True)
        self.x.mkdir(parents=True)
        self.export.write_text(json.dumps(dict(schema_version=1, as_of=CUTOFF, sessions=[])))
        self.assertEqual(self.select()["physical"], 0)
        self.discover()
        stamp = "2026-04-01T01:59:59+02:00"
        row = dict(type="user", timestamp=stamp, sessionId="external", isSidechain=False)
        self.write(self.c / "parent.jsonl", row)
        self.write(self.c / "child.jsonl", dict(row, isSidechain=True, parentSessionId="external",
                   cwd="/plugin", agentId="worker"))
        self.assertEqual(self.select()["excluded"], 1)
        unit, = self.rows()
        self.assertEqual(unit["month"], "2026-03")
        self.write(self.manifest, dict(unit, started_at=stamp))
        receipt = json.loads((self.out / "coverage.json").read_text())
        receipt.update(sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest())
        (self.out / "coverage.json").write_text(json.dumps(receipt))
        self.discover()

    def test_admission_requires_tracking_repair_even_for_outside_claim(self):
        for start in (START, LATE):
            with self.subTest(start=start):
                receipt = self.admission_fixture([dict(provider="codex", session_id="unjoined",
                    tracked=[dict(path="/plugin", start=start)])])
                self.assertEqual(receipt["unmatched"], 1)
                receipt.update(complete=True, certified_outside=True)
                (self.out / "coverage.json").write_text(json.dumps(receipt))
                self.discover(code=2)
                self.assertFalse(self.work.exists())
        self.write(self.x / "match.jsonl", dict(type="session_meta", timestamp=START,
                   payload=dict(id="unjoined", source="cli", cwd="/other")))
        receipt = self.admission_fixture([dict(provider="codex", session_id="unjoined",
            tracked=[dict(path="/plugin", start=START)])])
        self.assertEqual((receipt["unmatched"], receipt["admitted"]), (0, 3))
        self.discover()

    def test_admission_reconciles_tracking_breakdown(self):
        receipt = dict(self.admission_fixture(), future_only=0, unexplained=0, missing_fork_sources=0,
                       unresolved_edge_reasons={}, reconciliation_required=True)
        coverage = self.out / "coverage.json"
        coverage.write_text(json.dumps(receipt))
        self.discover()
        output = self.work / "corpus-manifest.json"
        self.assertEqual(json.loads(output.read_text())["coverage"], receipt)
        original = output.stat().st_ino, output.read_bytes()
        for case, changes in {
            "omitted future count": {"future_only": None},
            "hidden future": {"future_only": 1},
            "hidden unmatched": {"unexplained": 1},
            "unverified future": {"unmatched": 1, "future_only": 1},
            "unexplained fork": {"missing_fork_sources": 1},
            "unexplained parent": {"unresolved_edge_reasons": {"missing_parent": 1}},
            "clearance override": {"reconciliation_required": False},
        }.items():
            with self.subTest(case=case):
                changed = dict(receipt, **changes)
                coverage.write_text(json.dumps({k: v for k, v in changed.items() if v is not None}))
                self.discover(code=2)
                self.assertEqual((output.stat().st_ino, output.read_bytes()), original)

    def test_admission_refuses_concealed_tail(self):
        self.x.mkdir(parents=True)
        self.export.write_text(json.dumps(dict(schema_version=1, as_of=CUTOFF, sessions=[])))
        source = self.c / "partial.jsonl"
        self.write(source, dict(type="user", timestamp=START, cwd="/plugin"))
        with source.open("ab") as handle:
            handle.write(b'{"type":')
        receipt = self.select()
        unit, = self.rows()
        unit["copies"][0]["uncertainty"] = unit["uncertainty"] = []
        self.write(self.manifest, unit)
        receipt.update(complete=True, open_tail=0, uncertain_units=0,
                       sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest())
        (self.out / "coverage.json").write_text(json.dumps(receipt))
        self.discover(code=2)
        self.assertFalse(self.work.exists())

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
        self.export.write_text(json.dumps(dict(schema_version=1, as_of=CUTOFF, sessions=[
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

    def diagnostics(self):
        extra = ["--t3-metadata", self.export] if self.export.exists() else []
        p = self.cli("condense.py", "inventory-census", "--mac", "toy", "--output-dir", self.out,
                     "--claude-root", self.c, "--domain", "demo", "--domain-config", self.config,
                     "--as-of", CUTOFF, "--adjudicate-reasons", *extra)
        self.assertEqual(p.stderr, "")
        self.assertNotIn("PRIVATE_MARK", p.stdout)
        report = json.loads(p.stdout)
        self.assertEqual(set(report), {"units", "totals"})
        for unit in report["units"]:
            self.assertEqual(set(unit), {"unit_id", "uncertainty", "adjudicate_reasons"})
            self.assertRegex(unit["unit_id"], r"^[0-9a-f]{64}$")
            for label in unit["adjudicate_reasons"]:
                self.assertRegex(label, r"^[a-z][a-z0-9_]{0,39}$")
        return {u["unit_id"]: u for u in report["units"]}, report["totals"]

    @staticmethod
    def claude_key(sid, agent=None):
        return hashlib.sha256(json.dumps(["claude", sid, agent]).encode()).hexdigest()

    def reason_output(self, *flags, code=0):
        result = subprocess.run([sys.executable, SCRIPTS / "condense.py", "inventory-census",
            "--mac", "toy", "--output-dir", self.out, "--claude-root", self.c, "--domain", "demo",
            "--domain-config", self.config, "--as-of", CUTOFF, *flags],
            capture_output=True, env=RedactedEnv(dict(os.environ, HOME=str(self.home))), timeout=15)
        self.assertEqual(result.returncode, code, result.stderr)
        if code:
            self.assertIn(b"--reason-classes requires --adjudicate-reasons", result.stderr)
        else:
            self.assertEqual(result.stderr, b"")
            self.assertEqual(list(self.out.iterdir()), [])
        return result.stdout

    def reason_rows(self, sid, *commands):
        self.write(self.c / (sid + ".jsonl"), *(dict(type="tool_use", timestamp=END, name="Bash",
                   sessionId=sid, input=dict(command=command)) for command in commands))

    def test_reason_classes_require_diagnostics(self):
        self.assertEqual(self.reason_output("--reason-classes", code=2), b"")
        self.assertFalse(self.out.exists())

    def test_reason_classes_syntax(self):
        cases = {"heredoc": "cat <<END", "command_substitution": "echo $(date",
                 "process_substitution": "cat <(date)", "backtick": "echo `date`",
                 "quoted_substitution": 'echo "$(date"', "unterminated_quote": "echo 'oops",
                 "shlex_error": "echo tail\\"}
        for sid, cmd in cases.items():
            self.reason_rows(sid, cmd)
        self.reason_rows("more", "cat >(tee)", 'echo "oops', 'echo "`date`"')
        report = json.loads(self.reason_output("--adjudicate-reasons", "--reason-classes"))
        label = "unsupported_shell_syntax"
        units = {u["unit_id"]: u["adjudicate_reasons"] for u in report["units"]}
        for sid in cases:
            self.assertEqual(units[self.claude_key(sid)], {label: {sid: 1}})
        extra = ("process_substitution", "unterminated_quote", "quoted_substitution")
        self.assertEqual(units[self.claude_key("more")], {label: dict.fromkeys(extra, 1)})
        self.assertEqual(report["totals"], {label: dict.fromkeys(cases, 1) | dict.fromkeys(extra, 2)})

    def test_reason_classes_wrapper_allowlist(self):
        names = "timeout nohup sudo xargs nice time caffeinate uv npx bunx pnpm poetry pipx docker ssh".split()
        self.reason_rows("wrappers", *[f"/PRIVATE_MARK/{name} -lc 'run task'" for name in names],
                         "PRIVATE_MARK -c 'run task'", ["bash", "-c", "ssh -c 'run task'"])
        report = json.loads(self.reason_output("--adjudicate-reasons", "--reason-classes"))
        counts = {"unknown_shell_wrapper": dict.fromkeys(names, 1) | {"other": 1, "ssh": 2}}
        self.assertEqual(report["totals"], counts)
        self.assertEqual(report["units"][0]["adjudicate_reasons"], counts)

    def test_reason_classes_script_launchers(self):
        names = ("python python3 node ruby perl fish dash ksh osascript deno bun gtimeout "
                 "script su screen tmux ash csh tcsh mksh").split()
        self.check_wrapper_classes(names)

    def test_count_classes_keep_launcher_set(self):
        spec = importlib.util.spec_from_file_location("condense", SCRIPTS / "condense.py")
        parser = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(parser)
        launchers = ("timeout nohup env sudo xargs nice time caffeinate uv npx bunx pnpm poetry pipx "
                     "docker ssh bash sh zsh python python3 node ruby perl fish dash ksh osascript "
                     "deno bun gtimeout script su screen tmux ash csh tcsh mksh").split()
        self.assertEqual(parser.WRAPPER_NAMES, set(launchers))
        self.assertTrue(parser.WRAPPER_NAMES.isdisjoint(parser.WRAPPER_COUNT_CLASSES))

    def test_count_classes_keep_shell_operations(self):
        spec = importlib.util.spec_from_file_location("condense", SCRIPTS / "condense.py")
        parser = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(parser)
        prefixes = {"build": ["demo", "build"], "commit": ["git", "commit"]}
        cases = [
            ("git commit -m \"$(cat <<'EOF'\nmsg\nEOF\n)\"", ["commit"]),
            ("grep x <<EOF\ny\nEOF", []),
            ("jq . <<EOF\ny\nEOF", []),
            ("git -c a=b status", []),
        ]
        for command, expected in cases:
            with self.subTest(command=command):
                causes = {}
                self.assertEqual(list(parser.shell_operations(command, prefixes, causes=causes)), expected)
                self.assertEqual(causes, {})

    def test_non_script_c(self):
        spec = importlib.util.spec_from_file_location("condense", SCRIPTS / "condense.py")
        parser = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(parser)
        prefixes = {"build": ["demo", "build"], "commit": ["git", "commit"]}
        tools = {"grep", "egrep", "fgrep", "rg", "jq", "yq"}
        self.assertTrue(tools <= parser.WRAPPER_COUNT_CLASSES)
        cases = [(f'{name} -c "a b" file', [], {}) for name in sorted(tools)]
        cases.extend([
            ('/usr/bin/grep -c "a b" file', [], {}),
            ('grep -c "git commit" f', ["adjudicate"], {"embedded_command_prefix": None}),
            ('grep -c "$(echo a b)" f', [], {}),
        ])
        cases.extend((f'{name} -c "a b"', ["adjudicate"], {"unknown_shell_wrapper": name})
                     for name in ("python3", "node", "perl", "sed", "git"))
        for command, expected, reasons in cases:
            with self.subTest(command=command):
                causes = {}
                self.assertEqual(list(parser.shell_operations(command, prefixes, causes=causes)), expected)
                self.assertEqual(causes, reasons)
                self.assertEqual(list(parser.shell_operations(command, prefixes)), expected)

    # W59/W70 python -c. Synthetic scripts only; the selector parses them and nothing runs them.
    # Every python -c launch holds as unknown_shell_wrapper, as master holds python3 -c "a b".
    PY_PREFIXES = {"build": ["demo", "build"], "publish": ["demo", "publish"]}
    # W70: these cleared at 7a6920e5 under the static decider, which is gone. Each holds now.
    PY_NOW_HELD = [
        ("json_stdin", """python3 -c 'import json, sys; print(json.dumps(json.load(sys.stdin), indent=2, sort_keys=True))'"""),
        ("arithmetic", """python3 -c 'print(sum(i * i for i in range(10)) / 3)'"""),
        ("argv", """python3 -c 'import sys; print(len(sys.argv), sys.argv[1:])' one two"""),
        ("re_stdin", """python3 -c 'import re, sys; [print(m.group(1)) for m in re.finditer(r"id=(\\w+)$", sys.stdin.read(), re.M)]'"""),
        ("re_double_quoted", '''python3 -c "import re, sys; print(re.sub(r'\\s+$', '', sys.stdin.read()))"'''),
        ("counter", """python3 -c 'import collections, sys; print(collections.Counter(sys.stdin.read().split()).most_common(3))'"""),
        ("read_file", """python3 -c 'import json; print(json.load(open("data.json", encoding="utf-8"))["k"])'"""),
        ("multiline", "python3 -c 'import sys\nfor line in sys.stdin:\n    print(line.strip().upper())'"),
        ("python3_13", """python3.13 -c 'print(1 + 1)'"""),
        ("absolute", """/usr/local/bin/python3 -c 'print(1 + 1)'"""),
        ("env", """env PYTHONIOENCODING=utf-8 python3 -c 'print(1 + 1)'"""),
        ("argv_array", ["python3", "-c", "import sys; print(sys.argv)"]),
        ("dash_I", """python3 -I -c 'print(2 ** 10)'"""),
        ("dash_B", """python3 -B -c 'print(2 ** 10)'"""),
        ("grouped_Bc", """python3 -Bc 'print(2 ** 10)'"""),
        ("after_u", """python3 -u -c 'print(2 ** 10)'"""),
        ("uv_run", """uv run python3 -c 'print(2 ** 10)'"""),
        ("discard_output", """python3 -c 'print(2 ** 10)' >/dev/null 2>&1"""),
        ("redirect_before_c", """python3 2>/dev/null </dev/null -c 'print(2 ** 10)'"""),
        ("stdout_to_stderr", """python3 -c 'print(2 ** 10)' 1>&2"""),
        # W67 controls: input from a file, and a duplication with a space before the descriptor.
        ("stdin_file", """python3 -c 'import sys; print(len(sys.stdin.read()))' < data.txt"""),
        ("dup_spaced", """python3 -c 'print(2 ** 10)' 2>& 1"""),
    ]
    PY_HELD = [
        ("subprocess_list", """python3 -c 'import subprocess; subprocess.run(["demo", "build"])'"""),
        ("concat", """python3 -c 'import subprocess; subprocess.run(["de" + "mo", "bu" + "ild"])'"""),
        ("join", """python3 -c 'import subprocess; subprocess.run(" ".join(["de", "mo"]).split())'"""),
        ("percent", """python3 -c 'import os; os.system("%so %s" % ("dem", "bu"))'"""),
        ("fstring", """python3 -c 'import os; x = "mo"; os.system(f"de{x} bu")'"""),
        ("chr", """python3 -c 'import os; os.system("".join(map(chr, [100, 101, 109, 111])))'"""),
        ("os_system", """python3 -c 'import os; os.system("x y")'"""),
        ("os_popen", """python3 -c 'import os; os.popen("x y").read()'"""),
        ("os_exec", """python3 -c 'import os; os.execvp("x", ["x", "y"])'"""),
        ("os_spawn", """python3 -c 'import os; os.spawnlp(os.P_WAIT, "x", "x", "y")'"""),
        ("pty_spawn", """python3 -c 'import pty; pty.spawn(["x", "y"])'"""),
        ("dunder_import", """python3 -c '__import__("os").system("x y")'"""),
        ("importlib", """python3 -c 'import importlib; importlib.import_module("o" + "s").system("x y")'"""),
        ("getattr_builtins", """python3 -c 'getattr(__builtins__, "ex" + "ec")("print(1)")'"""),
        ("exec_literal", """python3 -c 'exec("print(1)")'"""),
        ("eval_computed", """python3 -c 'eval("1" + " + 1")'"""),
        ("compile_literal", """python3 -c 'print(compile("x = 1", "f", "exec"))'"""),
        ("import_alias", """python3 -c 'import os as o; o.system("x y")'"""),
        ("star_import", """python3 -c 'from subprocess import *; run(["x", "y"])'"""),
        ("from_alias", """python3 -c 'from os import system as s; s("x y")'"""),
        ("runpy", """python3 -c 'import runpy; runpy.run_path("x.py")'"""),
        ("ctypes", """python3 -c 'import ctypes; ctypes.CDLL(None).system(b"x y")'"""),
        ("multiprocessing", """python3 -c 'import multiprocessing; multiprocessing.Process(target=print).start()'"""),
        ("unlisted_module", """python3 -c 'import pathlib; print(pathlib.Path("x y").name)'"""),
        ("unknown_module", """python3 -c 'import zz_unlisted_mod; print(1 + 1)'"""),
        ("import_in_function", "python3 -c 'def f():\n    import json\n    return json.dumps(1)\nprint(f())'"),
        ("import_in_try", "python3 -c 'try:\n    import json\nexcept ImportError:\n    json = None\nprint(json)'"),
        ("write_then_run", """python3 -c 'open("t.sh", "w").write("x y")' && sh t.sh"""),
        ("redirect_then_run", """python3 -c 'print("x y")' > t.sh && sh t.sh"""),
        ("stderr_to_file", """python3 -c 'print("x y")' 2>t.sh"""),
        ("open_alias", """python3 -c 'f = open; f("t.sh", "w").write("x y")'"""),
        ("open_mode_arg", """python3 -c 'import sys; open("t.sh", sys.argv[1]).write("x y")' w"""),
        ("syntax_error", """python3 -c 'print(1 + )'"""),
        ("python2_print", """python -c 'print "x y"'"""),
        ("unsafe_env", """PYTHONPATH=lib python3 -c 'import json; print(1 + 1)'"""),
        ("inspect_env", """PYTHONINSPECT=1 python3 -c 'print(1 + 1)'"""),
        ("shell_expansion", '''python3 -c "print('$HOME x')"'''),
        ("outer_expansion", '''bash -c "python3 -c 'print(\\"$X y\\")'"'''),
        ("subclasses", """python3 -c 'print(().__class__.__bases__[0].__subclasses__())'"""),
        ("sys_modules", """python3 -c 'import sys; sys.modules["os"].system("x y")'"""),
        ("type_call", """python3 -c 'import sys; print(type(sys.stdin))'"""),
        ("breakpoint", """python3 -c 'breakpoint(); print(1 + 1)'"""),
        ("prefix_comment", """python3 -c 'print(1 + 1)  # demo build'"""),
        ("prefix_string", """python3 -c 'print("then demo build")'"""),
        # Forms the wrapper rule never held: the option comes first, uv runs it, or no space.
        ("unmodelled_X", """python3 -X dev -c 'print(1 + 1)'"""),
        ("unmodelled_i", """python3 -i -c 'print(1 + 1)'"""),
        ("unmodelled_W", """python3 -W error -c 'print(1 + 1)'"""),
        ("dash_I_process", """python3 -I -c 'import subprocess; subprocess.run(["x", "y"])'"""),
        ("grouped_process", """python3 -Bc 'import os; os.system("x y")'"""),
        ("after_u_process", """python3 -u -c 'import os; os.system("x y")'"""),
        ("uv_run_process", """uv run python3 -c 'import os; os.system("x y")'"""),
        # A tab is not a space, so the wrapper rule never saw a script here.
        ("tab_process", "python3 -c 'import\tos;os.system(\"x\")'"),
        # W63, from the pre-review of 9298ced4. Each case cleared or stayed unheld there.
        # A class pattern reads attributes by keyword name, and nothing checked those names.
        ("match_kwd_dunder", "python3 -c 'match 1:\n case int(__class__=k): print(k, \"x y\")'"),
        ("match_kwd_unlisted", "python3 -c 'K = int\nmatch 1:\n case K(zzz_unlisted=u): print(u)'"),
        ("match_kwd_underscore", "python3 -c 'match 1:\n case int(_x=k): print(k)'"),
        ("match_class_unlisted", "python3 -c 'match 1:\n case int(k): print(k)'"),
        # Dunder names bound as plain strings: a star or **rest capture, import as, an argument, a class.
        ("match_star_dunder", "python3 -c 'match [1]:\n case [*__x]: print(1)'"),
        ("match_rest_builtins", "python3 -c 'match {}:\n case {**__builtins__}: print(1)'"),
        ("import_as_builtins", "python3 -c 'import json as __builtins__\nprint(1)'"),
        ("dunder_argument", "python3 -c 'def f(__x): return 1\nprint(f(1))'"),
        ("dunder_class", "python3 -c 'class __K: pass\nprint(1)'"),
        # Redirect shapes the old pattern missed: read-write, and glued to the closing quote.
        ("redirect_read_write", """python3 -c 'print("x y")' 1<>t.sh"""),
        ("redirect_read_write_fd2", """python3 -c 'print("x y")' 2<>t.sh"""),
        # shlex glues >out onto the script, which then parses as a comparison with the bound name out.
        ("redirect_glued", """python3 -c 'out=1;print("x y")'>out"""),
        ("redirect_glued_append", """python3 -c 'out=1;print("x y")'>>out"""),
        # A bare python can be Python 2, where input() runs the text it reads.
        ("bare_python_input", """python -c 'x = input(); print(x, "x y")'"""),
        ("bare_python", """python -c 'print(1 + 1)'"""),
        # A redirect before -c, and a relative interpreter path with an option.
        ("redirect_before_c", """python3 2>/dev/null -c 'import os; os.system("x y")'"""),
        ("stdin_before_c", """python3 </dev/null -c 'import os; os.system("x y")'"""),
        ("relative_option", """./python3 -I -c 'import os; os.system("x y")'"""),
        ("venv_option", """.venv/bin/python -u -c 'import os; os.system("x y")'"""),
        # Output piped into an interpreter that runs its stdin.
        ("piped_interpreter", """python3 -c 'print("x y")' | python3"""),
        # W67, from Codex review r1 of 9ccc8025. Each case cleared there.
        # r1 #1: an input redirect took the rest of its word, or the next word, whole as its target.
        ("redirect_after_stdin", """python3 -c 'print(1 + 1)' </dev/null>out"""),
        ("redirect_after_stdin_spaced", """python3 -c 'print(1 + 1)' < /dev/null>out"""),
        # r1 #2: a quoted file named like a descriptor is a file, not a duplication.
        ("redirect_quoted_fd", """python3 -c 'print(1 + 1)' > '&1'"""),
        ("redirect_quoted_amp", """python3 -c 'print(1 + 1)' >'&'1"""),
        ("redirect_quoted_dup_target", """python3 -c 'print(1 + 1)' >&'1'"""),
        # r1 #3-5: a nested shell can add a pipe, a redirect, an assignment or an outer expansion
        # that the inner python line never sees, so python -c behind any nested shell holds.
        ("bash_c", '''bash -lc "python3 -c 'print(1 + 1)'"'''),
        ("nested_piped", '''bash -c "python3 -c 'print(input()) # copy'" | python3'''),
        ("nested_redirect", '''bash -c "python3 -c 'print(input()) # copy'" >out'''),
        ("nested_env", '''PYTHONPATH=lib bash -c "python3 -c 'import json; print(1 + 1)'"'''),
        ("nested_outer_expansion", '''EXTRA='>out'; bash -c "python3 -c 'print(1 + 1)' $EXTRA"'''),
        ("nested_heredoc", "bash <<'E'\npython3 -c 'print(1 + 1)'\nE"),
    ]
    PY_RELATIVE = ("""./python3 -c 'print(1 + 1)'""", """./python3 -I -c 'print(1 + 1)'""")
    PY_SUBSTITUTION = [
        ("python3", '''python3 -c "$(cat script.py)"''', "quoted_substitution"),
        ("bare", """python3 -c $(cat script.py)""", "command_substitution"),
        ("python3_13", '''python3.13 -c "$(cat script.py)"''', "quoted_substitution"),
    ]
    # W70: every falsifier from the review rounds of #1645, as (source, command[, prefixes]). Each
    # cleared at some head of the static decider; each must hold here. Parsed only, never run.
    PY_FALSIFIERS = [
        # Codex r1 (9ccc8025), BLOCKING #1-6, and the plan-council lift round.
        ("codex-r1-1", """python3 -c 'print(1 + 1)' </dev/null>out"""),
        ("codex-r1-1b", """python3 -c 'print(1 + 1)' < /dev/null>out"""),
        ("codex-r1-2", """python3 -c 'print(1 + 1)' > '&1'"""),
        ("codex-r1-3", '''bash -c "python3 -c 'print(input()) # copy'" | python3'''),
        ("codex-r1-3b", '''bash -c "python3 -c 'print(input()) # copy'" >out'''),
        ("codex-r1-4", '''PYTHONPATH=lib bash -c "python3 -c 'import json; print(1 + 1)'"'''),
        ("codex-r1-5", '''EXTRA='>out'; bash -c "python3 -c 'print(1 + 1)' $EXTRA"'''),
        ("codex-r1-6", """python3 -c 'print("demo --target=build")'""", {"build": ["demo", "--target=build"]}),
        ("council-lift", """X=$(python3 -c 'print(1 + 1)')"""),
        # Codex r2 (7a6920e5), BLOCKING #1-9.
        ("codex-r2-1", """LANG=C>out python3 -c 'print(1 + 1)'"""),
        ("codex-r2-1b", """env LANG=C>out python3 -c 'print(1 + 1)'"""),
        ("codex-r2-2", """OPTS='C PYTHONPATH=lib'; env LANG=$OPTS python3 -c 'import json; print(1 + 1)'"""),
        ("codex-r2-3", """python3 -c 'print(1 + 1)' x\\ #foo >out"""),
        ("codex-r2-3b", "python3 -c 'print(1 + 1)' x\\\n#foo >out"),
        ("codex-r2-4", """{ :; python3 -c 'print(input()) # copy'; } | python3"""),
        ("codex-r2-4b", "(\npython3 -c 'print(1 + 1)'\n) >out"),
        ("codex-r2-5", """exec >out; python3 -c 'print(1 + 1)'"""),
        ("codex-r2-5b", """export PYTHONPATH=lib; python3 -c 'import json; print(1 + 1)'"""),
        ("codex-r2-6", """python3 -c '1 '*' 1'"""),
        ("codex-r2-7", "python3 -c 'print(1 + 1)' >&\uff11"),
        ("codex-r2-7b", "python3 -c 'print(1 + 1)' >&1\rlog"),
        ("codex-r2-8", "'python3\n' -c 'print(1 + 1)'"),
        ("codex-r2-8b", "python3.\uff11\uff12 -c 'print(1 + 1)'"),
        ("codex-r2-9", """python3 -c 'print("demo --target=build>out")'""", {"build": ["demo", "--target=build"]}),
        # Claude r2 (7a6920e5), BLOCKING #1-4, and NON-BLOCKING #5-6 (now held too).
        ("claude-r2-1", "python3 -c 'print(1 + 1)'\r'import os; os.system(\"de\" + \"mo bu\" + \"ild\")'"),
        ("claude-r2-2", """python3 -c x={1,"'''"}';exec("print( 2)");y=0#'"'''}\""""),
        ("claude-r2-2b", """python3 -c 'print(2 '*' 3)'"""),
        ("claude-r2-3", """{ :; python3 -c 'print("x y")'; } > t.sh && sh t.sh"""),
        ("claude-r2-3b", """( :; python3 -c 'print("x y")'; ) > t.sh && sh t.sh"""),
        ("claude-r2-3c", """{ :; python3 -c 'print("import os")'; } | python3"""),
        ("claude-r2-3d", """for i in 1; do :; python3 -c 'print("x y")'; done > t.sh; sh t.sh"""),
        ("claude-r2-3e", """exec > t.sh; python3 -c 'print("x y")'; sh t.sh"""),
        ("claude-r2-4", """export PYTHONINSPECT=1; printf '%s' "$CODE" | python3 -c 'print(1 + 1)'"""),
        ("claude-r2-4b", """export PYTHONPATH=lib; python3 -c 'import json; print(1 + 1)'"""),
        ("claude-r2-4c", """PATH=./bin:$PATH; python3 -c 'print(1 + 1)'"""),
        ("claude-r2-4d", """python3() { eval "$2"; }; python3 -c '"$(printf de)mo" "bu""ild"'"""),
        ("claude-r2-nb5", """/private/var/tmp/x/python3 -c 'print(1 + 1)'"""),
        ("claude-r2-nb6", """uv run python3 -c 'print(2 ** 10)'"""),
        ("uv-run-options", """uv run --with rich python3 -c 'print(2 ** 10)'"""),
        ("uv-run-python-option", """uv run --python python3.12 python -c 'print(2 ** 10)'"""),
    ]

    def python_operations(self, command, prefixes=None):
        """Mirror DomainRules.operations: a parser refusal holds with its class."""
        spec = importlib.util.spec_from_file_location("condense", SCRIPTS / "condense.py")
        parser = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(parser)
        causes = {}
        try:
            return list(parser.shell_operations(command, prefixes or self.PY_PREFIXES, causes=causes)), causes
        except parser.UnsupportedShellSyntax as exc:
            return ["adjudicate"], {"unsupported_shell_syntax": exc.args[0]}

    def test_python_c_redirect_at_executable(self):
        for launcher, name in (("python3", "python3"), ("./python3.13", "python3.13"),
                               ("uv run python3", "uv")):
            for redirect in (" >out", ">out", ">>logs/out", "> out"):
                with self.subTest(launcher=launcher, redirect=redirect):
                    command = f"{launcher}{redirect} -c 'print(1)'"
                    self.assertEqual(self.python_operations(command),
                                     (["adjudicate"], {"unknown_shell_wrapper": name}))

    def test_python_redirect_literals_are_not_launches(self):
        for command in (["python3>out", "-c", "print(1)"], "'python3>out' -c 'print(1)'",
                        r"python3\>out -c 'print(1)'", "python3>out -m demo -c x"):
            with self.subTest(command=command):
                self.assertEqual(self.python_operations(command), ([], {}))

    def test_python_redirect_before_command_separator(self):
        command = "env MODE=test python3>log#1 -c 'print(1)'; echo done"
        self.assertEqual(self.python_operations(command),
                         (["adjudicate"], {"unknown_shell_wrapper": "python3"}))

    def test_python_c_formerly_cleared_holds(self):
        # W70: the static decider cleared these at 7a6920e5. With it removed, each holds with
        # master's reason for python3 -c "a b": unknown_shell_wrapper and the launcher's class.
        for label, command in self.PY_NOW_HELD:
            with self.subTest(case=label):
                name = {"python3_13": "python3.13", "uv_run": "uv"}.get(label, "python3")
                self.assertEqual(self.python_operations(command), (["adjudicate"], {"unknown_shell_wrapper": name}))

    def test_python_c_held(self):
        for label, command in self.PY_HELD:
            with self.subTest(case=label):
                operations, causes = self.python_operations(command)
                self.assertEqual(operations, ["adjudicate"])
                self.assertIn("unknown_shell_wrapper", causes)
                self.assertNotIn("python_c_script", causes)
        for command in self.PY_RELATIVE:
            self.assertEqual(self.python_operations(command), (["adjudicate"], {"unknown_shell_wrapper": "python3"}))
        for label, command, kind in self.PY_SUBSTITUTION:
            with self.subTest(case=label):
                self.assertEqual(self.python_operations(command), (["adjudicate"], {"unsupported_shell_syntax": kind}))

    def test_python_c_review_falsifiers_hold(self):
        # W70: every falsifier from Codex r1, Claude and Codex r2 and the council lift round holds.
        self.assertEqual(len(self.PY_FALSIFIERS), 40)
        for label, command, *prefixes in self.PY_FALSIFIERS:
            with self.subTest(case=label):
                operations, causes = self.python_operations(command, *prefixes)
                self.assertIn("adjudicate", operations)
                self.assertTrue(causes)

    # Not a -c launch: a script path, a module run, stdin and a later -c given to the script.
    PY_NOT_C = ("""python3 script.py -c x""", """python3 -m pytest -c pytest.ini""", """python3 - -c x""",
                """python3 -B -m json.tool -c""", """uv run pytest -c x""", """python3.13 tool.py""")
    PY_CAPTURE = ('''echo "$(python3 -c 'print(1 + 1)')"''', """X=$(python3 -c 'print(1 + 1)')""")
    PY_PREFIX_ARGS = {"build": ["demo", "--target=build"], "tag": ["demo", "tag:v1,v2"]}
    PY_PREFIX_CASES = ("""python3 -c 'print("demo --target=build")'""",
                       """python3 -c 'print(["demo", "--target=build"])'""",
                       """python3 -c 'print(1 + 1)  # demo tag:v1,v2'""",
                       """python3 -c 'print("demo --target=builds")'""",
                       """python3 -c 'print("xdemo --target=build")'""",
                       """python3 -c 'print(1 + 1)' demo --target=build""")

    def test_python_c_without_c_keeps_master(self):
        # These keep master's result: neither master nor this rule holds them.
        for command in self.PY_NOT_C:
            with self.subTest(command=command):
                self.assertEqual(self.python_operations(command), ([], {}))

    def test_python_c_substitution_holds(self):
        # W67, r1 #3: a command substitution is a nested shell too; its output feeds the outer command.
        for command in self.PY_CAPTURE:
            with self.subTest(command=command):
                self.assertEqual(self.python_operations(command), (["adjudicate"], {"unknown_shell_wrapper": "python3"}))

    def test_python_c_prefix_keeps_argument_boundaries(self):
        # W67, r1 #6: a configured argument with punctuation inside the script holds. W70: the
        # two controls cleared under the decider and hold now, as every python -c line does.
        for command in self.PY_PREFIX_CASES:
            with self.subTest(command=command):
                self.assertEqual(self.python_operations(command, self.PY_PREFIX_ARGS)[0], ["adjudicate"])
        # The whole prefix as separate words still counts as embedded_command_prefix.
        self.assertEqual(self.python_operations(self.PY_PREFIX_CASES[-1], self.PY_PREFIX_ARGS),
                         (["adjudicate"], {"unknown_shell_wrapper": "python3", "embedded_command_prefix": None}))

    def test_python_c_diagnostics_no_leak(self):
        mark = "PRIVATE_MARK"
        commands = (f"""python3 -c 'print("{mark}")'""", f"""python3 -c 'print("\\d {mark}")'""",
                    ["python3", "-c", f"print('{mark} x')"], f"""python3 -c 'import os; os.system("{mark} x")'""",
                    f"""python3 -I -c 'exec("{mark}")'""", f"""python3 -c 'print("{mark} demo build")'""")
        for i, command in enumerate(commands):
            self.reason_rows(f"held-{i}", command)
        units, totals = self.diagnostics()
        self.assertEqual(totals, {"unknown_shell_wrapper": 6})
        raw = self.reason_output("--adjudicate-reasons", "--reason-classes")
        self.assertNotIn(mark.encode(), raw)
        report = json.loads(raw)
        self.assertEqual(report["totals"], {"unknown_shell_wrapper": {"python3": 6}})
        for i in range(len(commands)):
            self.assertEqual(units[self.claude_key(f"held-{i}")]["uncertainty"], ["adjudicate"])

    def test_reason_classes_count_classes(self):
        names = ("ag wc head tail cut awk gawk sed sort uniq tr "
                 "psql mysql sqlite3 redis-cli duckdb "
                 "git gh npm yarn pip pip3 make cargo go swift xcrun codex claude gemini "
                 "python3.9 python3.10 python3.11 python3.12 python3.13 python3.14 "
                 "tar gzip bzip2 xz").split()
        self.check_wrapper_classes(names)

    def check_wrapper_classes(self, names):
        for name in names + ["unlisted"]:
            self.reason_rows(name, f'{name} -c "a b"', "demo build")
        label = "unknown_shell_wrapper"
        units, totals = self.diagnostics()
        self.assertEqual(totals, {label: len(names) + 1})
        report = json.loads(self.reason_output("--adjudicate-reasons", "--reason-classes"))
        classified = {u["unit_id"]: u for u in report["units"]}
        for name in names + ["unlisted"]:
            with self.subTest(name=name):
                key = self.claude_key(name)
                self.assertEqual(units[key]["uncertainty"], ["adjudicate"])
                kind = name if name in names else "other"
                self.assertEqual(classified[key], units[key] | {"adjudicate_reasons": {label: {kind: 1}}})

    def test_reason_classes_private_wrapper(self):
        name = "".join(("gh", "p", "_", "aB3" * 12))
        self.reason_rows("private", [name, "-lc", "run task"])
        raw = self.reason_output("--adjudicate-reasons", "--reason-classes")
        self.assertFalse(name.encode() in raw)
        self.assertEqual(json.loads(raw)["totals"], {"unknown_shell_wrapper": {"other": 1}})

    def test_reason_classes_default_bytes(self):
        self.reason_rows("same", "ssh -c 'demo build'; uv -c 'run task'; echo $(date")
        key = self.claude_key("same")
        counts = dict(embedded_command_prefix=1, unknown_shell_wrapper=1, unsupported_shell_syntax=1)
        unit = dict(unit_id=key, uncertainty=["adjudicate"], adjudicate_reasons=counts)
        expected = (json.dumps(dict(units=[unit], totals=counts)) + "\n").encode()
        self.assertEqual(self.reason_output("--adjudicate-reasons"), expected)
        counts.update(unknown_shell_wrapper={"ssh": 1}, unsupported_shell_syntax={"command_substitution": 1})
        self.assertEqual(json.loads(self.reason_output("--adjudicate-reasons", "--reason-classes")),
                         dict(units=[unit], totals=counts))

    def test_diagnostic_shell_causes(self):
        commands = {
            "bash_c_escaped_substitution": r'bash -lc "echo \$(demo build)"',
            "piped_shell_stdin": "cat PRIVATE_MARK | sh",
            "xargs_prefix_stdin": "xargs demo",
            "unknown_shell_wrapper": "other -lc 'run task'",
            "embedded_command_prefix": "launcher demo build",
            "unsupported_command": [1],
            "unsupported_shell_syntax": 'echo "$(demo build"',
            "wrapper_depth": "echo ok",
            "invalid_shell_input": None,
        }
        for _ in range(6):
            commands["wrapper_depth"] = "sh -c " + shlex.quote(commands["wrapper_depth"])
        for label, command in commands.items():
            self.write(self.c / (label + ".jsonl"), dict(type="tool_use", timestamp=END, name="Bash",
                       sessionId=label, input=dict(command=command) if command else "PRIVATE_MARK"))
        units, totals = self.diagnostics()
        self.assertEqual(totals, dict.fromkeys(commands, 1))
        for label in commands:
            unit = units[self.claude_key(label)]
            self.assertEqual(unit["uncertainty"], ["adjudicate"])
            self.assertEqual(unit["adjudicate_reasons"], {label: 1})
        self.assertEqual(list(self.out.iterdir()), [])

    def test_diagnostic_multicause_mirrors_and_default(self):
        self.x.mkdir(parents=True)
        call = dict(type="tool_use", name="Bash", input=dict(command="cat PRIVATE_MARK | sh"))
        row = dict(type="assistant", timestamp=START, sessionId="PRIVATE_MARK", cwd="/plugin/PRIVATE_MARK",
                   message=dict(content=[call, call, dict(call, input=dict(command="xargs demo"))]))
        self.write(self.c / "PRIVATE_MARK.jsonl", row, row)
        self.write(self.c / "mirror.jsonl", row)
        self.assertEqual(self.select()["admitted"], 1)
        before = {p.name: p.read_bytes() for p in self.out.iterdir()}
        self.assertEqual(set(before), {"domain-units.jsonl", "exclusions.jsonl", "edges.jsonl", "coverage.json"})
        self.assertNotIn(b"adjudicate_reasons", self.manifest.read_bytes())
        self.assertEqual([c["adjudicate_lines"] for c in self.rows()[0]["copies"]], [[1, 2], [1]])
        units, totals = self.diagnostics()
        self.assertEqual(totals, {"piped_shell_stdin": 3, "xargs_prefix_stdin": 3})
        key = self.claude_key("PRIVATE_MARK")
        self.assertEqual(units, {key: dict(unit_id=key, uncertainty=["adjudicate"], adjudicate_reasons=totals)})
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.out.iterdir()})

    def test_diagnostic_record_causes(self):
        rows = {"undated_cwd": dict(cwd="/PRIVATE_MARK"),
                "undated_tool_call": dict(type="tool_use", name="Bash"),
                "undated_identity": dict(type="user", sessionId="undated_identity"),
                "ambiguous_path": dict(timestamp=END, cwd="PRIVATE_MARK"),
                "open_tail": dict(timestamp=END)}
        for label, row in rows.items():
            self.write(self.c / (label + ".jsonl"), dict(timestamp=START, sessionId=label), row)
        with (self.c / "open_tail.jsonl").open("a") as handle:
            handle.write('{"PRIVATE_MARK":')
        units, totals = self.diagnostics()
        self.assertEqual(totals, dict.fromkeys(rows, 1))
        for label in rows:
            self.assertEqual(units[self.claude_key(label)]["adjudicate_reasons"], {label: 1})

    def test_diagnostic_deferred_identity(self):
        blob = dict(type="api-request-blob", sessionId="a")
        self.write(self.c / "a.jsonl", blob, blob, dict(sessionId="a", timestamp=START), blob, blob)
        self.write(self.c / "b.jsonl", blob, dict(sessionId="b", timestamp=START))
        units, totals = self.diagnostics()
        self.assertEqual(totals, {"undated_identity": 3})
        self.assertEqual(units[self.claude_key("a")]["adjudicate_reasons"], {"undated_identity": 2})

    def test_diagnostic_tracked_and_future(self):
        self.x.mkdir(parents=True)
        row = dict(timestamp=START, sessionId="a", cwd="relative")
        self.write(self.c / "a.jsonl", row)
        self.write(self.c / "mirror.jsonl", row)
        self.write(self.c / "future.jsonl", dict(timestamp=LATE, sessionId="b", cwd="relative"))
        self.export.write_text(json.dumps(dict(schema_version=1, as_of=CUTOFF, sessions=[
            dict(provider="claude", session_id="a", tracked=[dict(path="/PRIVATE_MARK/../x", start=START)])])))
        self.select()
        units, totals = self.diagnostics()
        self.assertEqual(totals, {"ambiguous_path": 3})
        self.assertEqual({k: u["uncertainty"] for k, u in units.items()},
                         {r["unit_id"]: r["uncertainty"] for r in self.rows("exclusions.jsonl")})
        self.assertEqual(units[self.claude_key("b")]["adjudicate_reasons"], {})

    def test_diagnostic_overlapping_wrapper_and_parser_error(self):
        row = dict(timestamp=START, sessionId="a", type="tool_use", name="Bash")
        self.write(self.c / "a.jsonl", dict(row, input=dict(command="other -c 'demo build'")),
                   dict(row, input=dict(command="echo PRIVATE_MARK\\")))
        units, totals = self.diagnostics()
        self.assertEqual(totals, {"unknown_shell_wrapper": 1, "embedded_command_prefix": 1,
                                  "unsupported_shell_syntax": 1})
        self.assertEqual(units[self.claude_key("a")]["uncertainty"], ["adjudicate"])

    def test_diagnostic_graph_causes(self):
        def child(sid, *parents):
            row = dict(timestamp=START, sessionId=sid, isSidechain=True, agentId=sid)
            self.write(self.c / (sid + ".jsonl"), *[dict(row, parentSessionId=p) for p in parents] or [row])
        child("a")
        self.write(self.c / "b.jsonl", dict(timestamp=START, sessionId="b"))
        child("c", "absent")
        child("d", "b", "e")
        self.write(self.c / "e.jsonl", dict(timestamp=START, sessionId="e"))
        self.export.write_text(json.dumps(dict(schema_version=1, as_of=CUTOFF, sessions=[
            dict(provider="claude", session_id="b", delegate_of=dict(provider="claude", session_id="a", agent_id="a")),
            dict(provider="claude", session_id="e", delegate_of=dict(provider="claude", session_id="e"))])))
        units, totals = self.diagnostics()
        labels = ["missing_parent_id", "ancestor_adjudicate", "missing_parent",
                  "conflicting_parents", "cyclic_ancestry"]
        self.assertEqual(totals, dict.fromkeys(labels, 1))
        for sid, label in zip("abcde", labels):
            key = self.claude_key(sid, sid if sid in "acd" else None)
            self.assertEqual(units[key]["adjudicate_reasons"], {label: 1})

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

    def test_parse_shell_substitution(self):
        self.shell("X=$(demo build) demo publish")
        self.assertEqual([r["reasons"] for r in self.rows()], [["build", "publish"]])

    def test_parse_shell_quoted(self):
        for command, expected in (('OUT="$(demo build 2>&1)"', "build"), ('echo "$(demo publish)"', "publish"),
                                  ('X="${Y:-$(demo build)}"', "build"), ('tee log "$(demo publish)"', "publish")):
            self.shell(command)
            self.assertEqual([r["reasons"] for r in self.rows()], [[expected]])

    def test_parse_shell_nested(self):
        for command in ('echo "$(echo "$(demo build)")"', "echo $(echo $(demo build))",
                        "echo $(# )\ndemo build)", r"""echo $(printf ')' ")" \); demo build)"""):
            self.shell(command)
            self.assertEqual([r["reasons"] for r in self.rows()], [["build"]])

    def test_parse_shell_literal_data(self):
        for header in ("cat > f <<'END'", 'tee f <<"END"', "> f <<'END'"):
            self.shell(f"{header}\n$(demo publish)\ndemo build\nEND")
            self.assertEqual(self.rows("exclusions.jsonl")[0]["reason"], "no_match")

    def test_parse_shell_data_expansion(self):
        self.shell("cat <<END\n'$(demo build)'\n\\$(demo publish)\nEND\ndemo publish")
        self.assertEqual([op["name"] for r in self.rows() for op in r["operations"]], ["build", "publish"])
        self.shell("X=$(cat <<END\n) $(demo build)\nEND\n)")
        self.assertEqual([r["reasons"] for r in self.rows()], [["build"]])

    def test_parse_shell_script_input(self):
        for shell in ("bash", "env X=1 /bin/sh -s", "zsh"):
            self.shell(f"{shell} <<'END'\ndemo build\nEND")
            self.assertEqual([r["reasons"] for r in self.rows()], [["build"]])
        self.shell("bash <<END -c 'demo publish'\ndemo build\nEND")
        self.assertEqual([r["reasons"] for r in self.rows()], [["publish"]])
        self.shell("bash <<END\necho $(demo publish)\ndemo build\nEND")
        self.assertEqual([op["name"] for r in self.rows() for op in r["operations"]], ["publish", "build"])

    def test_parse_shell_interpreter(self):
        names = "python python3 node ruby perl ssh osascript deno bun".split()
        self.reason_rows("stdin", *(f"{name} - <<'END'\nPRIVATE_MARK\nEND" for name in names))
        raw = self.reason_output("--adjudicate-reasons", "--reason-classes")
        self.assertFalse(b"PRIVATE_MARK" in raw)
        self.assertEqual(json.loads(raw)["totals"], {"heredoc_interpreter_stdin": len(names)})

    def test_parse_shell_interpreter_wrapper_overlap(self):
        spec = importlib.util.spec_from_file_location("condense", SCRIPTS / "condense.py")
        parser = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(parser)
        # Simulate widening the wrapper list before its opaque subset is computed.
        added = parser.STDIN_INTERPRETERS - parser.WRAPPER_NAMES
        parser.WRAPPER_NAMES.update(added)
        parser.OPAQUE_STDIN_WRAPPERS.update(added)
        for name in sorted(parser.STDIN_INTERPRETERS):
            with self.subTest(name=name):
                causes = {}
                operations = list(parser.shell_operations(f"{name} - <<'E'\nE", {}, causes=causes))
                self.assertEqual(operations, ["adjudicate"])
                self.assertEqual(causes, {"heredoc_interpreter_stdin": None})

    def test_embedded_prefix_substitutions(self):
        spec = importlib.util.spec_from_file_location("condense", SCRIPTS / "condense.py")
        parser = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(parser)
        prefixes = {"build": ["demo", "build"], "commit": ["git", "commit"]}
        message = "$(cat <<'EOF'\ndemo build\nEOF\n)"
        cases = [
            ("bare", "watch $(echo demo) build", ["adjudicate"]),
            ("quoted", 'watch "$(echo demo)" build', ["adjudicate"]),
            ("whole", "watch $(echo demo build)", ["adjudicate"]),
            ("joined", "watch de$(echo mo) build", ["adjudicate"]),
            ("two words", 'watch "$(echo demo)" "$(echo build)"', ["adjudicate"]),
            ("quoted alone", 'watch "$(echo demo build)"', []),
            ("joined alone", "watch de$(echo mo build)", ["adjudicate"]),
            ("joined suffix", "watch $(echo demo bu)ild", ["adjudicate"]),
            ("joined prefix", "watch pre$(echo demo) build", ["adjudicate"]),
            ("quoted joined", 'watch "x$(echo demo)" build', ["adjudicate"]),
            ("quoted joined alone", 'watch "x$(echo demo build)"', []),
            ("wrong neighbor", 'watch "$(echo demo)" other', []),
            ("commit message", f'git commit -m "{message}"', ["commit"]),
        ]
        for label, command, expected in cases:
            with self.subTest(case=label):
                causes = {}
                self.assertEqual(list(parser.shell_operations(command, prefixes, causes=causes)), expected)
                self.assertEqual(causes, {"embedded_command_prefix": None} if expected == ["adjudicate"] else {})

    def test_shell_command_position_holds(self):
        cases = {
            "command_substitution": ["$(echo demo) build", "$(echo de)mo build", "X=1 $(echo demo) build",
                                     "timeout 5 $(echo demo) build", 'X="$(date)" $(echo demo) build',
                                     "echo $( $(demo build) )"],
            "quoted_substitution": ['"$(echo demo)" build', 'env X=$(date) "$(echo demo)" build',
                                    '/bin/timeout 5 pre"$(date)"$(date)'] +
                                   [f'{runner} "$(echo demo)" build' for runner in
                                    ("exec", "command", "builtin", "eval", "source", ".")],
            "heredoc": [f"{runner} <<'E'\nE" for runner in
                        ("source /dev/stdin", ". /dev/stdin", 'eval "$(cat)"', "exec sh", "command sh", "builtin eval")],
        }
        expected = {}
        for kind, commands in cases.items():
            for i, command in enumerate(commands):
                sid = f"{kind}-{i}"
                self.reason_rows(sid, command)
                expected[sid] = kind
        report = json.loads(self.reason_output("--adjudicate-reasons", "--reason-classes"))
        units = {u["unit_id"]: u["adjudicate_reasons"] for u in report["units"]}
        for sid, kind in expected.items():
            with self.subTest(sid=sid):
                self.assertEqual(units.get(self.claude_key(sid)), {"unsupported_shell_syntax": {kind: 1}})

    def test_parse_shell_tabs_and_header(self):
        self.shell("demo <<-END build | tee f\n\tdemo publish\n\tEND")
        self.assertEqual([r["reasons"] for r in self.rows()], [["build"]])

    def test_parse_shell_inner_holds(self):
        self.reason_rows("inner", "echo $(cat f | sh)", "echo $(" * 6 + "date" + ")" * 6)
        self.assertEqual(self.diagnostics()[1], {"piped_shell_stdin": 1, "wrapper_depth": 1})

    def test_shell_ambiguous_holds(self):
        cases = {
            "command_substitution": ["echo $(date", "echo $((1+2))", "echo $(case x in x) :;; esac)"],
            "quoted_substitution": ['echo "$(date"', 'echo "$(case x in x) :;; esac)"'],
            "heredoc": ["cat <<END\n END", "cat <<<x", "cat <<A <<B\nA\nB", "cat <<A; cat <<B\nA\nB",
                        "bash -e -c 'demo build' <<A\nA", "> f bash <<A\nA", "sudo bash <<A\nA"],
            "backtick": ["cat <<END\n`date`\nEND"],
            "process_substitution": ["echo $(cat <(date))"],
        }
        for label, commands in cases.items():
            self.reason_rows(label, *commands)
        report = json.loads(self.reason_output("--adjudicate-reasons", "--reason-classes"))
        self.assertEqual(report["totals"], {"unsupported_shell_syntax": {k: len(v) for k, v in cases.items()}})

    def test_r2_substitutions(self):
        for command in ('OUT="`demo build`"', "diff <(demo build) x",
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
                   dict(type="user", timestamp=START, sessionId="primary", cwd="/plugin"))
        self.export.write_text(json.dumps(dict(schema_version=1, as_of=CUTOFF, sessions=[])))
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
        self.assertEqual(cov["t3"], "unavailable")
        self.discover(code=2)
        self.assertFalse(self.work.exists())

    def test_b2_open_tail(self):
        self.x.mkdir(parents=True)
        self.export.write_text(json.dumps(dict(schema_version=1, as_of=CUTOFF, sessions=[])))
        path = self.c / "live.jsonl"
        self.write(path, dict(type="user", timestamp=START, sessionId="live", cwd="/plugin"))
        with path.open("ab") as f:
            f.write(b'{"type":"assistant","message":')
        cov = self.select()
        self.assertEqual((cov["open_tail"], cov["parse_errors"]), (1, 0))
        self.assertEqual(self.rows()[0]["uncertainty"], ["open_tail"])
        self.discover(code=2)
        self.assertFalse(self.work.exists())
        with path.open("ab") as f:
            f.write(b'{},"timestamp":"' + END.encode() + b'"}')
        self.assertEqual(self.select()["open_tail"], 0)
        self.assertEqual(self.rows()[0]["uncertainty"], [])
        self.discover()

    def archive_fixture(self):
        self.x.mkdir(parents=True)
        self.c.mkdir(parents=True)
        self.export.write_text(json.dumps(dict(schema_version=1, as_of=CUTOFF, sessions=[])))
        row = dict(type="user", timestamp=END, cwd="/plugin", sessionId="archive",
                   message=dict(content="Verify the synthetic blue café fixture"))
        data = b'{"type":"summary"}\r\n' + json.dumps(row, ensure_ascii=False).encode()
        archive = self.c / "source.jsonl.gz"
        archive.write_bytes(gzip.compress(data))
        return archive, data

    def test_gzip_only_matches_plain_discovery_and_citations(self):
        archive, data = self.archive_fixture()
        outputs = []
        for path in (archive, self.c / "source.jsonl"):
            if path != archive:
                archive.unlink()
                path.write_bytes(data)
            self.work = self.home / (path.suffix + "-work")
            cov = self.select()
            self.assertTrue(cov["complete"])
            self.assertEqual(cov["admitted"], 1)
            unit, = self.rows()
            self.discover()
            manifest = json.loads((self.work / "corpus-manifest.json").read_text())
            self.assertEqual(manifest["coverage"], cov)
            session, = manifest["sessions"]
            self.assertEqual(session["src"], str(path))
            self.assertEqual(session["size"], len(data))
            self.assertEqual(session["label"], unit["unit_id"])
            self.assertEqual(session["copies"], unit["copies"])
            self.assertEqual(session["source_id"], unit["copies"][0]["source_id"])
            self.assertNotIn("synthetic blue", json.dumps(manifest))
            self.assertEqual(list(self.work.iterdir()), [self.work / "corpus-manifest.json"])
            self.cli("weave-run.py", "prepare", "--workdir", self.work)
            context, = (self.work / "mine-context").glob("*.md")
            hits = [line for line in context.read_text().splitlines() if line.startswith("[jsonl_line=")]
            self.assertEqual(hits, ["[jsonl_line=2] USER: Verify the synthetic blue café fixture"])
            outputs.append((session["label"], session["source"], session["size"], hits))
        self.assertEqual(outputs[0], outputs[1])

    def test_show_line_plain_and_gzip(self):
        archive, data = self.archive_fixture()
        data += b'\n{"type":"summary","text":"blue.*"}\n' + b"{}\n" * 12 + b'{"text":"blue"}'
        archive.write_bytes(gzip.compress(data))
        for path in (archive, archive.with_suffix("")):
            with self.subTest(suffix=path.suffix):
                if path != archive:
                    archive.unlink()
                    path.write_bytes(data)
                self.select()
                self.discover()
                manifest = self.work / "corpus-manifest.json"
                before = manifest.read_bytes()
                label = self.rows()[0]["unit_id"]
                args = ("weave-run.py", "show-line", "--workdir", self.work, "--label", label)
                self.assertEqual(self.cli(*args, "--line", "2").stdout, data.splitlines()[1].decode() + "\n")
                self.assertEqual(self.cli(*args, "--find", "blue").stdout, "2\n3\n16\n")
                self.assertEqual(self.cli(*args, "--line", "16").stdout, '{"text":"blue"}')
                self.assertEqual(self.cli(*args, "--find", "blue.*").stdout, "3\n")
                self.assertEqual(self.cli(*args, "--find", "absent", code=1).stdout, "")
                self.assertEqual(self.cli(*args, "--line", "17", code=1).stdout, "")
                self.assertEqual(self.cli(*args, "--line", "0", code=2).stdout, "")
                self.assertEqual(self.cli(*args[:-1], "missing", "--line", "1", code=2).stdout, "")
                self.assertEqual(manifest.read_bytes(), before)
                self.assertEqual(list(self.work.iterdir()), [manifest])

    def test_gzip_prepare_and_citations_refuse_same_stat_swap(self):
        archive, data = self.archive_fixture()
        # Stored blocks guarantee equal compressed sizes across zlib versions.
        archive.write_bytes(gzip.compress(data, compresslevel=0))
        stat = archive.stat()
        self.select()
        self.discover()
        session, = json.loads((self.work / "corpus-manifest.json").read_text())["sessions"]
        archive.write_bytes(gzip.compress(data.replace(b"blue", b"pink"), compresslevel=0))
        os.utime(archive, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual((archive.stat().st_size, archive.stat().st_mtime_ns), (stat.st_size, stat.st_mtime_ns))
        for command, *extra in [("prepare",), ("show-line", "--label", session["label"], "--line", "2"),
                                ("show-line", "--label", session["label"], "--find", "pink")]:
            with self.subTest(command=command, extra=extra):
                result = self.cli("weave-run.py", command, "--workdir", self.work, *extra,
                                  code=1 if command == "prepare" else 2)
                self.assertEqual(result.stdout, "")
                self.assertIn("decoded source digest mismatch", result.stderr)
                self.assertNotRegex(result.stderr, "Traceback|pink|blue")
        self.assertEqual(session["decoded_sha256"], hashlib.sha256(data).hexdigest())
        self.assertFalse(list((self.work / "mine-context").glob("*.md")))

    def test_gzip_prepare_reports_corruption_without_traceback(self):
        archive, _ = self.archive_fixture()
        self.select()
        self.discover()
        stat = archive.stat()
        archive.write_bytes(archive.read_bytes()[:-8] + bytes(8))
        os.utime(archive, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        result = self.cli("weave-run.py", "prepare", "--workdir", self.work, code=1)
        self.assertIn("unreadable or corrupt domain source", result.stderr)
        self.assertNotRegex(result.stderr, "Traceback|synthetic blue")
        self.assertFalse(list((self.work / "mine-context").glob("*.md")))

    def test_gzip_codex_multimember_requires_export_and_keeps_line_numbers(self):
        self.c.mkdir(parents=True)
        self.x.mkdir(parents=True)
        archive = self.x / "only.jsonl.gz"
        meta = dict(type="session_meta", timestamp=START, payload=dict(id="one", cwd="/plugin"))
        call = dict(type="response_item", timestamp=END, payload=dict(
            type="function_call", name="new_answers", arguments="{}", call_id="verify"))
        archive.write_bytes(b"".join(gzip.compress(json.dumps(r).encode() + b"\n") for r in (meta, call)))
        cov = self.select()
        self.assertFalse(cov["complete"])
        self.discover(code=2)
        self.assertFalse(self.work.exists())
        self.export.write_text(json.dumps(dict(schema_version=1, as_of=CUTOFF, sessions=[])))
        cov = self.select()
        self.assertTrue(cov["complete"])
        self.discover()
        result = json.loads((self.work / "corpus-manifest.json").read_text())
        self.assertEqual(result["coverage"], cov)
        session, = result["sessions"]
        self.assertEqual(session["source"], "codex")
        self.assertEqual(session["copies"][0]["operations"][0]["line"], 2)
        self.cli("weave-run.py", "prepare", "--workdir", self.work)
        context, = (self.work / "mine-context").glob("*.md")
        self.assertIn("[jsonl_line=2] tool_call new_answers", context.read_text())

    def test_gzip_stale_or_missing_archive_keeps_previous_manifest(self):
        archive, data = self.archive_fixture()
        self.select()
        self.discover()
        output = self.work / "corpus-manifest.json"
        original = output.stat().st_ino, output.read_bytes()
        archive.write_bytes(gzip.compress(data + b"\n{}\n"))
        self.discover(code=2)
        archive.unlink()
        self.discover(code=2)
        self.assertEqual((output.stat().st_ino, output.read_bytes()), original)

    def test_gzip_decoder_limits_records_and_total_bytes(self):
        spec = importlib.util.spec_from_file_location("domain_source", SCRIPTS / "domain_source.py")
        adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adapter)
        archive, _ = self.archive_fixture()
        archive.write_bytes(gzip.compress(b"{}\n" * 100))
        copy = dict(src=str(archive), size=archive.stat().st_size, mtime=archive.stat().st_mtime)
        for record, total in [(2, 300), (3, 299)]:
            adapter.MAX_RECORD_BYTES, adapter.MAX_SOURCE_BYTES = record, total
            with self.assertRaisesRegex(ValueError, "exceeds limits"):
                list(adapter.decoded_lines(copy))
        adapter.MAX_SOURCE_BYTES = 300
        self.assertEqual(len(list(adapter.decoded_lines(copy))), 100)

    def test_gzip_exact_mirror_prefers_plain(self):
        archive, data = self.archive_fixture()
        plain = archive.with_suffix("")
        plain.write_bytes(data)
        self.select()
        self.discover()
        session, = json.loads((self.work / "corpus-manifest.json").read_text())["sessions"]
        self.assertEqual(session["src"], str(plain))
        self.assertEqual(session["copies"], sorted(self.rows()[0]["copies"], key=lambda c: c["source_id"]))

    def test_gzip_divergent_or_extended_mirror_keeps_both_ranges(self):
        archive, data = self.archive_fixture()
        archive.with_suffix("").write_bytes(data)
        for changed in (data.replace(b"blue", b"pink"), data + b"\n{}\n"):
            with self.subTest(length=len(changed)):
                archive.write_bytes(gzip.compress(changed))
                self.select()
                self.discover()
                session, = json.loads((self.work / "corpus-manifest.json").read_bytes())["sessions"]
                self.assertEqual(sum(r["end"] - r["start"] for r in session["ranges"]), 3)
                self.assertEqual(len(session["ranges"][0]["sources"]), 2)

    def test_gzip_invalid_stream_alone(self):
        self.check_invalid_archive(mirror=False)

    def test_gzip_invalid_stream_even_with_plain_mirror(self):
        self.check_invalid_archive(mirror=True)

    def check_invalid_archive(self, mirror):
        archive, data = self.archive_fixture()
        if mirror:
            archive.with_suffix("").write_bytes(data)
        self.write(self.c / "first.jsonl", dict(type="user", timestamp=END, cwd="/plugin", sessionId="first"))
        self.assertEqual(self.select()["admitted"], 2)
        stream = archive.read_bytes()
        invalid = [stream[:-1], stream[:-8] + bytes(8), b"bad header", gzip.compress(b""),
                   gzip.compress(data + b"\n{broken\n"), gzip.compress(data + b"\n[]\n"),
                   gzip.compress(data + b'\n{"n":NaN}\n'), gzip.compress(data + b'\n{"v":"\xff"}')]
        for index, bad in enumerate(invalid):
            with self.subTest(case=index):
                archive.write_bytes(bad)
                # Rebind the inventory so size/mtime checks alone cannot pass this test.
                units = self.rows()
                copy, = [c for u in units for c in u["copies"] if c["src"] == str(archive)]
                copy.update(size=len(bad), mtime=archive.stat().st_mtime)
                self.write(self.manifest, *units)
                coverage = self.out / "coverage.json"
                receipt = json.loads(coverage.read_text())
                receipt.update(sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest())
                coverage.write_text(json.dumps(receipt))
                result = self.discover(code=2)
                self.assertNotIn("DISCOVERED", result.stdout)
                self.assertRegex(result.stderr, "corrupt domain source|empty domain source|invalid domain JSONL")
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn("broken", result.stderr)
                self.assertFalse(self.work.exists())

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
        result = self.cli("weave-run.py", "show-line", "--workdir", self.work,
                          "--label", legacy[0]["label"], "--line", "1")
        self.assertEqual(result.stdout, main.read_text())
        self.export.write_text(json.dumps(dict(schema_version=1, as_of=CUTOFF, sessions=[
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
