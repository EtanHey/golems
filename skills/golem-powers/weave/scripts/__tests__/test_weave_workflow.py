"""Stubbed-agent proof for scripts/weave_workflow.js over the real weave_loop.py state machine.

Loop helpers in the harness run the exact commands from the helper prompt; readers are scripted.
No provider, network or private corpus.
"""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
WORKFLOW = SCRIPTS / "weave_workflow.js"
HARNESS = Path(__file__).resolve().parent / "workflow_harness.mjs"
LOOP = SCRIPTS / "weave_loop.py"
SKILL = SCRIPTS.parent
NODE = shutil.which("node")


class WeaveWorkflow(unittest.TestCase):
    def setUp(self):
        if NODE is None:
            self.fail("node is required to run the workflow harness")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.wd = Path(self.temp.name)
        (self.wd / "mine-context").mkdir()
        for label in ["worker-a", "center", "worker-b"]:
            (self.wd / "mine-context" / f"{label}.md").write_text(f"# {label}\nuser_messages: 3\n")
        sessions = [dict(label=label, centerpiece=label == "center",
                         ctx=str(self.wd / "mine-context" / f"{label}.md"),
                         src=f"corpus/{label}.jsonl", out=f"findings/{label}.jsonl")
                    for label in ["worker-a", "center", "worker-b"]]
        (self.wd / "batch-manifest.json").write_text(json.dumps({"batches": [{"sessions": sessions}]}))
        self.bank = self.wd / "questions.md"
        self.bank.write_text("# Synthetic bank\n\nA1. What worked?\n")

    def loop(self, *args, rc=0):
        result = subprocess.run([sys.executable, "-B", str(LOOP), *args, "--workdir", str(self.wd)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, rc, result.stdout + result.stderr)
        return result

    def state(self):
        return json.loads((self.wd / "loop/state.json").read_text())

    def run_workflow(self, rows=None, die=None, partial=None, **overrides):
        args = dict(workdir=str(self.wd), bank=str(self.bank), skillDir=str(SKILL),
                    readerModel="reader-model-pin", opsModel="ops-model-pin", wave=2)
        args.update(overrides)
        args = {k: v for k, v in args.items() if v is not None}
        scenario = self.wd / "scenario.json"
        scenario.write_text(json.dumps(dict(args=args, rows=rows or {}, die=die or {}, partial=partial or {})))
        result = subprocess.run([NODE, str(HARNESS), str(WORKFLOW), str(scenario)],
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def snapshot(self):
        return json.loads(self.loop("round").stdout)

    def write_complete(self, item, rows=()):
        """All four miner files, as a finished reader leaves them."""
        Path(item["out"]).write_text("".join(json.dumps(row) + "\n" for row in rows))
        Path(item["answers"]).write_text(json.dumps({"A1": "NO-EVIDENCE"}))
        Path(item["denominator"]).write_text(json.dumps(dict(session=item["target"], model="m", user_messages=2)))
        Path(item["children"]).write_text("[]")

    def tree(self):
        return {str(p.relative_to(self.wd)): (p.read_bytes(), p.stat().st_mtime_ns)
                for p in sorted(self.wd.rglob("*")) if p.is_file()} | {
                    str(p.relative_to(self.wd)) + "/": None for p in self.wd.rglob("*") if p.is_dir()}

    def mine_key(self, label):
        return next(k for k, item in self.state()["scheduled"].items()
                    if item["kind"] == "mine" and item["target"] == label)

    def test_followups_and_unverified_claims_expand_rounds_until_two_dry(self):
        self.loop("init")
        claim = "runner skipped the verify round"
        rows = {
            "mine:center": [dict(id="c#1", claim=claim, verified=False, followups=[
                dict(kind="regather", target="worker-a", why="did worker-a see the same skip?")])],
            "verify": [dict(id="v#1", claim=claim, verified=True)],
        }
        out = self.run_workflow(rows=rows)
        self.assertIsNone(out["error"])
        self.assertEqual(out["result"]["status"], "DRY_STOP")
        rounds = self.state()["rounds"]
        self.assertEqual(len(rounds), 3)
        self.assertEqual(sorted(i["kind"] for i in rounds[1]["items"]), ["regather", "verify"])
        self.assertTrue(all(i["why"] == "confirmation sweep" for i in rounds[2]["items"]))
        self.assertEqual([r["dry"] for r in rounds], [False, True, True])
        self.assertEqual(self.state()["unverified"], {})

    def test_all_empty_readers_stop_after_two_dry_rounds(self):
        self.loop("init")
        out = self.run_workflow()
        self.assertEqual(out["result"], dict(status="DRY_STOP", stop_reason="two-dry-rounds", rounds=2, dry_streak=2))
        rounds = self.state()["rounds"]
        self.assertEqual(len(rounds), 2)
        self.assertTrue(all(i["why"] == "confirmation sweep" for i in rounds[1]["items"]))

    def test_dead_reader_is_retried_once(self):
        self.loop("init")
        out = self.run_workflow(die={"worker-a": 1})
        self.assertEqual(out["result"]["status"], "DRY_STOP")
        self.assertEqual(out["reads"][self.mine_key("worker-a")], 2)
        self.assertEqual(out["reads"][self.mine_key("center")], 1)

    def test_reader_dead_after_retries_is_reported_and_round_not_ingested(self):
        self.loop("init")
        out = self.run_workflow(die={"worker-a": "always"}, retries=1)
        key = self.mine_key("worker-a")
        self.assertEqual(out["result"], dict(status="COVERAGE_LOSS", round=1, dead=[key]))
        self.assertEqual(out["reads"][key], 2)
        self.assertFalse(self.state()["rounds"][0]["ingested"])
        self.assertFalse(any(c["label"] == "loop:ingest" for c in out["calls"]))

    def test_waves_respect_the_concurrency_bound(self):
        self.loop("init")
        out = self.run_workflow(wave=2)
        self.assertEqual(out["maxInFlight"], 2)  # three round-1 readers, two at a time

    def test_every_agent_call_pins_its_model(self):
        self.loop("init")
        out = self.run_workflow(readerEffort="medium", opsEffort="low")
        self.assertTrue(out["calls"])
        for call in out["calls"]:
            reader = call["label"].startswith("read:")
            self.assertEqual(call["model"], "reader-model-pin" if reader else "ops-model-pin", call)
            self.assertEqual(call["effort"], "medium" if reader else "low", call)

    def test_missing_model_pin_refuses_before_any_agent(self):
        self.loop("init")
        out = self.run_workflow(readerModel=None)
        self.assertEqual(out["error"], "args.readerModel is required")
        self.assertEqual(out["calls"], [])

    def test_backstop_is_returned_not_synthesized(self):
        self.loop("init", "--max-rounds", "1")
        rows = {"mine:center": [dict(id="c#1", claim="needs a second look", followups=[
            dict(kind="regather", target="worker-b", why="second look")])]}
        out = self.run_workflow(rows=rows)
        self.assertEqual(out["result"]["status"], "BACKSTOP_HIT")
        self.assertFalse(any("SYNTHESIZE" in line for line in out["logs"]))

    def test_new_questions_go_to_the_bank_and_regather_matching_sessions(self):
        (self.wd / "condensed-index.jsonl").write_text("".join(
            json.dumps(dict(session_id=label, text=body)) + "\n"
            for label, body in [("center", "ratchet runner question"), ("worker-a", "other"),
                                ("worker-b", "unrelated")]))
        self.loop("init")
        rows = {"mine:center": [dict(id="c#1", claim="ratchet runner stalls",
                                     new_questions=["Why does the ratchet runner stall?"])]}
        out = self.run_workflow(rows=rows)
        self.assertEqual(out["result"]["status"], "DRY_STOP")
        self.assertIn("Why does the ratchet runner stall?", self.bank.read_text())
        regather = [i["target"] for r in self.state()["rounds"] for i in r["items"] if i["kind"] == "regather"]
        self.assertIn("center", regather)

    def test_round_on_a_fresh_workdir_writes_nothing(self):
        before = self.tree()
        self.loop("round", rc=2)
        self.assertEqual(self.tree(), before)
        self.assertFalse((self.wd / "loop").exists())

    def test_round_on_a_started_run_writes_nothing(self):
        self.loop("init")
        self.loop("next")
        (self.wd / "loop/.lock").write_text("held!")
        before = self.tree()
        self.snapshot()
        self.assertEqual(self.tree(), before)
        self.assertEqual((self.wd / "loop/.lock").read_text(), "held!")

    def test_items_carry_manifest_context_and_every_miner_path(self):
        self.loop("init")
        self.loop("next")
        item = next(i for i in self.snapshot()["items"] if i["target"] == "center")
        base = item["out"][:-len(".jsonl")]
        self.assertEqual([item[k] for k in ("answers", "denominator", "children")],
                         [f"{base}.answers.json", f"{base}.denominator.json", f"{base}.children.json"])
        self.assertEqual(item["session"]["ctx"], str(self.wd / "mine-context/center.md"))
        self.assertEqual(item["session"]["src"], "corpus/center.jsonl")
        self.assertNotIn("out", item["session"])  # the round item's out wins over the batch plan's

    def test_each_missing_or_broken_miner_file_keeps_the_item_missing(self):
        self.loop("init")
        self.loop("next")
        item = next(i for i in self.snapshot()["items"] if i["target"] == "center")
        self.write_complete(item)
        self.assertNotIn(item["key"], self.snapshot()["missing"])  # empty findings are a valid receipt
        for name, broken in [("answers", "{}"), ("denominator", '{"session": "center", "model": "m"}'),
                             ("children", "{}"), ("out", '{"half": ')]:
            self.write_complete(item)
            Path(item[name]).write_text(broken)
            self.assertIn(item["key"], self.snapshot()["missing"], name)
            Path(item[name]).unlink()
            self.assertIn(item["key"], self.snapshot()["missing"], name)

    def test_reader_that_dies_after_the_findings_file_is_missing_never_dry(self):
        self.loop("init")
        out = self.run_workflow(partial={"worker-a": "always"}, retries=1)
        key = self.mine_key("worker-a")
        self.assertEqual(out["result"], dict(status="COVERAGE_LOSS", round=1, dead=[key]))
        self.assertFalse(self.state()["rounds"][0]["ingested"])

    def test_reader_that_died_halfway_once_is_retried_and_completes(self):
        self.loop("init")
        out = self.run_workflow(partial={"worker-a": 1})
        self.assertEqual(out["result"]["status"], "DRY_STOP")
        self.assertEqual(out["reads"][self.mine_key("worker-a")], 2)

    def test_readers_get_no_competing_schema_and_their_full_item(self):
        self.loop("init")
        out = self.run_workflow()
        reads = [c for c in out["calls"] if c["label"].startswith("read:")]
        self.assertTrue(reads)
        self.assertFalse(any(c["schema"] for c in reads))
        self.assertTrue(all(c["schema"] for c in out["calls"] if c["label"].startswith("loop:")))
        mine = next(i for i in out["items"] if i["kind"] == "mine" and i["target"] == "center")
        self.assertEqual(mine["session"]["ctx"], str(self.wd / "mine-context/center.md"))
        self.assertTrue(mine["denominator"].endswith(".denominator.json"))

    def test_corpus_only_session_widened_by_the_sweep_gets_its_exact_context(self):
        """Reviewer's mixed case: two sessions with prepared contexts, one already has findings,
        so only the fresh one enters the batch; the sweep widens the other."""
        (self.wd / "mixed").mkdir()
        wd = (self.wd / "mixed").resolve()  # weave_loop resolves its workdir; compare like for like
        (wd / "mine-context").mkdir()
        (wd / "findings").mkdir()
        corpus = [dict(label="proj/fresh", source="claude", src=str(wd / "fresh.jsonl"), centerpiece=False, size=2),
                  dict(label="proj/mined", source="claude", src=str(wd / "mined.jsonl"), centerpiece=False, size=1)]
        (wd / "corpus-manifest.json").write_text(json.dumps({"sessions": corpus}))
        for stem in ("proj__fresh", "proj__mined"):
            (wd / "mine-context" / f"{stem}.md").write_text(f"# {stem}\nuser_messages: 4\n")
        (wd / "findings" / "proj__mined.jsonl").write_text(json.dumps(dict(id="old#1", claim="earlier find")) + "\n")
        batches = subprocess.run([sys.executable, "-B", str(SCRIPTS / "weave-run.py"), "batches", "--workdir", str(wd),
                                  "--size", "8"], capture_output=True, text=True)
        self.assertEqual(batches.returncode, 0, batches.stderr)
        planned = json.loads((wd / "batch-manifest.json").read_text())["batches"][0]["sessions"]
        self.assertEqual([s["label"] for s in planned], ["proj/fresh"])
        self.wd = wd
        self.bank = wd / "questions.md"
        self.bank.write_text("# Synthetic bank\n\nA1. What worked?\n")
        self.loop("init")
        out = self.run_workflow()
        self.assertIsNone(out["error"])
        self.assertEqual(out["result"]["status"], "DRY_STOP")
        widened = [i for i in out["items"] if i["kind"] == "widen" and i["target"] == "proj/mined"]
        self.assertTrue(widened)
        self.assertEqual(widened[0]["session"]["ctx"], str(wd / "mine-context" / "proj__mined.md"))
        self.assertEqual(widened[0]["session"]["src"], str(wd / "mined.jsonl"))
        self.assertEqual(widened[0]["session"], {k: v for k, v in planned[0].items() if k != "out"}
                         | dict(label="proj/mined", src=str(wd / "mined.jsonl"),
                                ctx=str(wd / "mine-context" / "proj__mined.md")))

    def test_restart_after_ingest_runs_pending_questions_before_next(self):
        (self.wd / "condensed-index.jsonl").write_text("".join(
            json.dumps(dict(session_id=label, text=body)) + "\n"
            for label, body in [("center", "ratchet runner question"), ("worker-a", "other"),
                                ("worker-b", "unrelated")]))
        self.loop("init")
        self.loop("next")
        for item in self.snapshot()["items"]:
            rows = ([dict(id="c#1", claim="ratchet runner stalls",
                          new_questions=["Why does the ratchet runner stall?"])]
                    if item["target"] == "center" else [])
            self.write_complete(item, rows)
        self.loop("ingest", "--round", "1")  # the run stopped here, before questions
        self.assertEqual(self.snapshot()["questions_pending"], 1)
        out = self.run_workflow()
        self.assertIsNone(out["error"])
        self.assertEqual(out["result"]["status"], "DRY_STOP")
        self.assertIn("Why does the ratchet runner stall?", self.bank.read_text())
        labels = [c["label"] for c in out["calls"] if c["label"].startswith("loop:")]
        self.assertLess(labels.index("loop:questions"), labels.index("loop:next"))

    def test_resumed_round_reads_only_missing_outputs(self):
        self.loop("init")
        self.loop("next")
        item = next(i for i in self.snapshot()["items"] if i["target"] == "center")
        self.write_complete(item)
        out = self.run_workflow()
        self.assertEqual(out["result"]["status"], "DRY_STOP")
        self.assertNotIn(item["key"], out["reads"])
        self.assertEqual(out["reads"][self.mine_key("worker-a")], 1)


if __name__ == "__main__":
    unittest.main()
