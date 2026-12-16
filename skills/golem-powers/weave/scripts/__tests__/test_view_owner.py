"""Synthetic pre-pack CLI contract. No host discovery or ambient marker files."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1]
TEXT = "quartz-sentinel " + "x" * 5000 + " LÚNA לולו"
MAP = {"schema": "synthetic-markers-v1", "rules": [
    {"literal": "lu\u0301na", "class": "praise", "polarity": "positive"},
    {"literal": "לול", "class": "repair", "polarity": "negative"},
    {"literal": "לו", "class": "emphasis", "polarity": "neutral"},
]}


def event(row, actor="owner", delivery="direct", **changes):
    item = dict(row=row, id=f"opaque-event-{row}", turn_id=f"opaque-turn-{row}",
                role="user", kind="ask", text=TEXT,
                provenance=dict(actor=actor, delivery=delivery))
    item.update(changes)
    return item


def stream(*items):
    return dict(stream="opaque-stream", revision="opaque-revision", first=10,
                last=9 + len(items), last_complete=items[-1]["id"], events=list(items))


class OwnerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / "events.json"
        self.rules = Path(folder.name) / "markers.json"

    def run_cli(self, *args, script="view_owner.py"):
        return subprocess.run([sys.executable, SCRIPTS / script, *args],
                              capture_output=True, text=True, timeout=10)

    def invoke(self, source, rules=MAP, *, invalid=False):
        self.source.write_text(json.dumps(source), encoding="utf-8")
        self.rules.write_text(json.dumps(rules), encoding="utf-8")
        result = self.run_cli(self.source, self.rules)
        if invalid:
            self.rejected(result)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        for hidden in ("quartz-sentinel", "opaque-", "lúna", "לו", "future-sender"):
            self.assertNotIn(hidden, result.stdout.casefold())
        return json.loads(result.stdout)

    def rejected(self, result):
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "invalid owner input\n")

    def test_repeat_echo_and_origin_counts(self):
        data = stream(event(10), event(11, kind="echo", echo_of="opaque-event-10"),
                      event(12), event(13, delivery="relay"), event(14, "agent"),
                      event(15, delivery="inherited"), event(16, delivery="synthetic"),
                      event(17, "future-sender"), event(18, role="assistant"),
                      event(19, kind="correction", turn_id="opaque-turn-12", text="quiet"))
        report = self.invoke(data)
        self.assertEqual(report["origins"], dict(owner=3, echo=1, relay=1, agent_user=1,
                                                inherited=1, synthetic=1, uncertain=2, other=0))
        rows = report["rows"]
        self.assertEqual([r["row"] for r in rows], list(range(10, 20)))
        self.assertEqual(len({r["event_ref"] for r in rows}), 10)
        self.assertEqual(rows[1]["echo_of"], rows[0]["event_ref"])
        self.assertEqual(rows[2]["turn_ref"], rows[-1]["turn_ref"])
        self.assertNotEqual(rows[0]["turn_ref"], rows[2]["turn_ref"])
        self.assertEqual(rows[7]["actor"], "unknown")
        self.assertEqual([r["row"] for r in rows if r["uncertain"]], [17, 18])
        self.assertEqual([len(r["markers"]) for r in rows], [4, 0, 4, 0, 0, 0, 0, 0, 0, 0])
        self.assertEqual(report["classes"]["emphasis"], 4)
        self.assertEqual(report["classes"]["repair"], 2)
        self.assertEqual(report["polarities"], dict(positive=2, negative=2, neutral=4, uncertain=0))
        self.assertEqual(rows[0]["markers"][0],
                         {"position": 5017, "class": "praise", "polarity": "positive"})
        encoded = json.dumps(MAP, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        self.assertEqual(report["map_version"], hashlib.sha256(encoded.encode()).hexdigest())
        view = self.source.parent / "packed"
        self.assertEqual(self.run_cli("pack", self.source, view, script="view_pack.py").returncode, 0)
        restored = self.run_cli("verify", self.source, view, script="view_pack.py")
        self.assertEqual(restored.returncode, 0)
        self.assertEqual(self.invoke(json.loads(restored.stdout)), report)

    def test_zero_owner_and_marker_denominators(self):
        data = stream(event(10, "agent", kind="call", call_id="job", role="assistant"),
                      event(11, "tool", kind="result", call_id="job", role="tool"))
        report = self.invoke(data)
        self.assertEqual(report["origins"]["owner"], 0)
        self.assertEqual(report["origins"]["uncertain"], 0)
        self.assertEqual(report["origins"]["other"], 2)
        self.assertEqual(len(report["classes"]), 10)
        self.assertFalse(any(report["classes"].values()))
        self.assertFalse(any(report["polarities"].values()))
        quiet = self.invoke(stream(event(10, text="quiet")))
        self.assertEqual(quiet["origins"]["owner"], 1)
        self.assertFalse(any(quiet["classes"].values()))

    def test_self_overlap_and_map_revision(self):
        rules = {"schema": MAP["schema"], "rules": [
            {"literal": "aba", "class": "repetition", "polarity": "uncertain"}]}
        data = stream(event(10, text="ababa"))
        report = self.invoke(data, rules)
        self.assertEqual([m["position"] for m in report["rows"][0]["markers"]], [0, 2])
        self.assertNotEqual(report["map_version"], self.invoke(data)["map_version"])

    def test_missing_and_conflicting_evidence(self):
        data = stream(event(10, provenance={}), event(11, delivery="unseen"),
                      event(12, role="future-sender"), event(13, kind="result", call_id="job"),
                      event(14, provenance={}))
        data["events"][0].update(kind="call", call_id="job")
        report = self.invoke(data)
        self.assertEqual(report["origins"]["uncertain"], 5)
        self.assertEqual(report["origins"]["owner"], 0)

    def test_reject_malformed_stream(self):
        for change in (dict(truncated=True), dict(size_bytes=1), dict(compacted=True),
                       dict(row=True), dict(id=""), dict(turn_id=None), dict(role=[]),
                       dict(kind="echo", echo_of="missing"), dict(provenance=None),
                       dict(provenance={"actor": []}), dict(text=42)):
            self.invoke(stream({**event(10), **change}), invalid=True)
        source = stream(event(10), event(11))
        source["events"].pop()
        self.invoke(source, invalid=True)
        self.invoke(stream(event(10), event(11, kind="echo", echo_of="opaque-event-10",
                                           text="changed")), invalid=True)

    def test_reject_unsafe_map_and_diagnostics(self):
        for change in (dict(literal=""), {"class": "quartz-sentinel"},
                       dict(polarity="quartz-sentinel"), dict(literal=12)):
            self.invoke(stream(event(10)), dict(MAP, rules=[{**MAP["rules"][0], **change}]),
                        invalid=True)
        self.invoke(stream(event(10)), dict(MAP, schema="other"), invalid=True)
        self.invoke(stream(event(10)), dict(MAP, rules=MAP["rules"] * 2), invalid=True)
        self.source.write_text('{"text":"quartz-sentinel","text":"duplicate"}', encoding="utf-8")
        self.rejected(self.run_cli(self.source, self.rules))
        self.rejected(self.run_cli("quartz-sentinel", self.rules))
        self.rejected(self.run_cli())
