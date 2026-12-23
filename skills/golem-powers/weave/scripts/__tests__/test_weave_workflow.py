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
        sessions = [dict(label=label, centerpiece=label == "center")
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

    def run_workflow(self, rows=None, die=None, **overrides):
        args = dict(workdir=str(self.wd), bank=str(self.bank), skillDir=str(SKILL),
                    readerModel="reader-model-pin", opsModel="ops-model-pin", wave=2)
        args.update(overrides)
        args = {k: v for k, v in args.items() if v is not None}
        scenario = self.wd / "scenario.json"
        scenario.write_text(json.dumps(dict(args=args, rows=rows or {}, die=die or {})))
        result = subprocess.run([NODE, str(HARNESS), str(WORKFLOW), str(scenario)],
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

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

    def test_resumed_round_reads_only_missing_outputs(self):
        self.loop("init")
        self.loop("next")
        item = next(i for i in self.state()["rounds"][0]["items"] if i["target"] == "center")
        Path(item["out"]).write_text("")
        out = self.run_workflow()
        self.assertEqual(out["result"]["status"], "DRY_STOP")
        self.assertNotIn(item["key"], out["reads"])
        self.assertEqual(out["reads"][self.mine_key("worker-a")], 1)


if __name__ == "__main__":
    unittest.main()
