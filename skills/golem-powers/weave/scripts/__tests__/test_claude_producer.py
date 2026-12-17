"""Exercise the public CLI on two real census passes over a synthetic root."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

S = Path(__file__).resolve().parents[1]
CLI = S / "claude_producer.py"
STAMP = "2025-01-01T00:00:00Z"
END = "2025-02-01T00:00:00Z"
SCRIPTS = ("condense", "domain_source", "view_pack", "view_owner", "view_check",
           "privacy_gate", "claude_producer")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def message(role, content, **extra):
    return dict(type=role, timestamp=STAMP, sessionId="main", cwd="/sample",
                isSidechain=False, message=dict(role=role, content=content), **extra)


ASK = message("user", "garden")
ANSWER = message("assistant", "rain")
BLOB = dict(type="api-request-blob", sessionId="main", message=dict(content="snapshot"))
QUEUE = dict(type="queue-operation", timestamp=STAMP, sessionId="main")
NAME_UNLISTED = "--name-unlisted-types"
INVALID_TAGS = ("Upper", "under_score", "1first", "a"*41, "newline\n", 1, [], None, "")


def dated(typ, **fields):
    return dict(type=typ, timestamp=STAMP, sessionId="main", cwd="/sample", **fields)


ATTACHMENT = dated("attachment", attachment=dict(type="file", filename="skip-note.txt",
                                                 content="skip-attachment-body"))
PROGRESS = dated("progress", toolUseID="tool-1",
                 data=dict(type="tool_heartbeat", message="skip-progress-body"))
SUMMARY = dated("summary", leafUuid="leaf-1", summary="skip-summary-body")
HISTORY = dated("file-history-snapshot", messageId="m1", isSnapshotUpdate=False,
                snapshot=dict(note="skip-history-body"))
SYSTEM_NOTE = dated("system", subtype="turn_duration", durationMs=1, content="skip-system-body")


def load_producer():
    sys.path.insert(0, str(S))
    try:
        import claude_producer
        return claude_producer
    finally:
        sys.path.pop(0)


class ClaudeProducer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        workspace = self.root / "docs.local" / "private"
        workspace.mkdir(mode=0o700, parents=True)
        self.output = workspace / "candidate"
        self.versions = {"grep": digest(Path("/usr/bin/grep")), "gate": digest(S / "privacy_gate.py")}
        # External scanner protocol doubles. The gate's built-in checks run unchanged.
        for name in ("redact-secrets", "redact-gaps", "livekit-ids", "redact-email",
                     "residual-count", "shapes", "hotvals"):
            folder = "phase2/claude-stages/tool" if name in ("shapes", "hotvals") else "pilot/tool"
            path = self.root / folder / (name + ".py")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"""import sys, json
sys.path.insert(0, {str(S)!r})
import privacy_gate
name = {name!r}
n = len(sys.argv) - (1 if name == 'residual-count' else 3 if name == 'hotvals' else 2)
obj = privacy_gate.clean_reports(n)[name]
print(obj if name in ('redact-secrets', 'residual-count') else json.dumps(obj))
""")
            self.versions[name] = digest(path)
        historical = self.root / "side/hotvals/HASHES.json"
        historical.parent.mkdir(parents=True)
        historical.write_text(json.dumps({"global": ["a"*64], "scoped": {}}))
        (self.root / "current").write_text(json.dumps({"global": ["b"*64], "scoped": {}}))
        (self.root / "receipt").write_text("synthetic")
        self.index = dict(path="current", sha256=digest(self.root / "current"),
                          historical_sha256=digest(historical), built_utc=END, required_since=STAMP,
                          receipt="receipt", receipt_sha256=digest(self.root / "receipt"))

    def invoke(self, *rows, child=False, parent=True, mutate=None, reason=None, prior_mac="M4", flags=(),
               encode_row=json.dumps):
        path = self.inputs / "main.jsonl"
        if child:
            if parent:
                path.write_text(json.dumps(ASK) + "\n")
            path = self.inputs / "main/subagents/agent-a.jsonl"
            path.parent.mkdir(parents=True)
            rows = [dict(r, isSidechain=True, agentId="a") for r in rows]
        path.write_text("".join(encode_row(row) + "\n" for row in rows))
        config = self.root / "domain"
        config.write_text(json.dumps(dict(schema_version=1, domain="sample", paths=["/sample"], tools={}, commands={})))
        for folder, args in [("prior", []), ("domain-out", ["--domain", "sample", "--as-of", END,
                                                           "--domain-config", config])]:
            subprocess.run([sys.executable, "-B", S / "condense.py", "inventory-census",
                            "--mac", prior_mac if folder == "prior" else "M4", "--output-dir", self.root / folder,
                            "--claude-root", self.inputs, *args], capture_output=True, check=True, timeout=10)
        inv = self.root / "domain-out"
        units = inv / "domain-units.jsonl"
        values = list(map(json.loads, units.read_bytes().splitlines()))
        unit, = [u for u in values if u["is_native"] == child]
        if mutate:
            mutate(unit)
            units.write_text("".join(json.dumps(u) + "\n" for u in values))
            coverage = inv / "coverage.json"
            coverage.write_text(json.dumps(dict(json.loads(coverage.read_bytes()), sha256=digest(units))))
        pin = self.root / "pin"
        prior = self.root / "prior/session-inventory.jsonl"
        info = dict(unit="U0001", unit_id=unit["unit_id"], cwd="/sample", domain="sample",
                    inventory=str(inv), coverage_sha256=digest(inv / "coverage.json"),
                    edges_sha256=digest(inv / "edges.jsonl"), prior=str(prior), prior_sha256=digest(prior),
                    scripts={p.name: digest(p) for p in (S / (n+".py") for n in SCRIPTS) if p.exists()},
                    root=str(self.root), scanner_versions=self.versions, index=self.index)
        pin.write_text(json.dumps(info))
        result = subprocess.run([sys.executable, "-I", "-B", CLI, *flags, pin, digest(pin), self.output],
                                capture_output=True, timeout=45)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(result.returncode, 2 if reason else 0, result.stdout)
        report = json.loads(result.stdout)
        self.stdout = result.stdout
        self.report = report
        self.assertEqual(report["deliveries"], 0)
        if reason:
            self.assertEqual(report["deferred" if reason == "size" else "held"], reason)
            self.assertFalse(self.output.exists())
            self.assertNotIn(b"garden", result.stdout)
            return report
        self.assertTrue(report["admitted"])
        self.assertEqual(report["gates"], [9, 9])
        self.assertEqual(report["source"], digest(self.output / "source.json"))
        self.assertEqual(report["checks"], digest(self.output / "checks.json"))
        self.assertEqual(report["preflight"], digest(self.output / "preflight.json"))
        self.assertEqual(self.output.stat().st_mode & 0o077, 0)
        self.assertFalse((self.output / "event-bodies.txt").exists())
        return json.loads((self.output / "source.json").read_bytes())["events"]

    def test_outside_docs_local(self):
        self.output = self.root / "candidate"
        report = self.invoke(ASK, reason="workspace")
        self.assertEqual(report["records"], 0)

    def test_shared_parent(self):
        self.output.parent.chmod(0o750)
        self.invoke(ASK, reason="workspace")

    def test_symlink_parent(self):
        alias = self.output.parent.with_name("alias")
        alias.symlink_to(self.output.parent, target_is_directory=True)
        self.output = alias / "candidate"
        self.invoke(ASK, reason="workspace")

    def test_main(self):
        query = {"text": "rain", "q": "tomorrow"}
        call = message("assistant", [dict(type="tool_use", id="a", name="lookup", input=query)])
        result = message("user", [dict(type="tool_result", tool_use_id="a", content="sun"*1800)])
        events = self.invoke(ASK, call, result, ANSWER)
        self.assertEqual([e["kind"] for e in events], ["ask", "call", "result", "outcome"])
        self.assertEqual(events[1]["call_id"], events[2]["call_id"])
        self.assertEqual(json.loads(events[1]["text"]), query)
        self.assertEqual(events[2]["text"], "sun"*1800)
        self.assertEqual(len(list((self.output / "view").glob("*.txt"))), 1)

    def test_bound(self):
        events = self.invoke(ASK, ANSWER, child=True)
        self.assertEqual([e["text"] for e in events], ["garden", "rain"])
        self.assertNotEqual(events[0]["provenance"]["actor"], "owner")

    def test_lowercase_prior(self):
        events = self.invoke(ASK, child=True, prior_mac="m4")
        self.assertEqual([e["text"] for e in events], ["garden"])

    def test_wrong_prior_host(self):
        self.invoke(ASK, prior_mac="m1", reason="invalid_or_changed")

    def test_other_prior_spelling(self):
        self.invoke(ASK, prior_mac="M4 ", reason="invalid_or_changed")

    def test_unbound(self):
        self.invoke(ASK, child=True, parent=False, reason="uncertainty")

    def test_unbound_even_if_flags_cleared(self):
        self.invoke(ASK, child=True, parent=False, mutate=lambda u: u.update(uncertainty=[]),
                    reason="parent")

    def test_bookkeeping(self):
        events = self.invoke(dict(type="mode", mode="plan", sessionId="main"), ASK)
        self.assertEqual([e["native_line"] for e in events], [2])

    def assert_queue_private(self):
        self.assertNotIn("queued-only", json.dumps(self.report))
        for path in self.output.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"queued-only", path.read_bytes(), path)

    def test_queue_exchange(self):
        events = self.invoke(dict(QUEUE, operation="enqueue", content="queued-only"),
                             ASK, ANSWER, dict(QUEUE, operation="dequeue"))
        baseline = ClaudeProducer()
        baseline.setUp()
        self.addCleanup(baseline.doCleanups)
        plain = baseline.invoke(ASK, ANSWER)
        self.assertEqual(events, [dict(e, native_line=e["native_line"] + 1) for e in plain])
        for key in ("events", "body_bytes"):
            self.assertEqual(self.report[key], baseline.report[key])
        self.assertEqual(baseline.report["skipped_queue"], 0)
        self.assertEqual(self.report["skipped_queue"], 2)
        self.assert_queue_private()

    def test_queue_remove(self):
        events = self.invoke(ASK, dict(QUEUE, operation="remove", content="queued-only"), ANSWER)
        self.assertEqual([(e["turn_id"], e["text"]) for e in events], [("t1", "garden"), ("t1", "rain")])
        self.assertEqual(self.report["skipped_queue"], 1)
        self.assert_queue_private()

    def test_queue_selector_parity(self):
        condense = load_producer().condense
        state = condense.DiskState(":memory:")
        self.addCleanup(state.db.close)
        rows = []
        for operation in ("enqueue", "dequeue", "remove", "popAll"):
            for fields in ({}, dict(content="queued-only"),
                           dict(content=[dict(type="text", text="queued-only")], cwd="/sample",
                                session_id="main", isSidechain=False, is_subagent=False,
                                parentSessionId=None, parent_session_id=None)):
                row = dict(QUEUE, operation=operation, **fields)
                self.assertEqual(list(condense.events(row, "claude", state)), [])
                rows.append(row)
        events = self.invoke(ASK, *rows, ANSWER)
        self.assertEqual([e["native_line"] for e in events], [1, len(rows) + 2])
        self.assertEqual(self.report["skipped_queue"], len(rows))
        self.assert_queue_private()

    def assert_skipped_exchange(self, rows, markers):
        condense = load_producer().condense
        state = condense.DiskState(":memory:")
        self.addCleanup(state.db.close)
        for row in rows:
            self.assertEqual(list(condense.events(row, "claude", state)), [])

        events = self.invoke(rows[0], ASK, rows[1], ANSWER, *rows[2:])
        baseline = ClaudeProducer()
        baseline.setUp()
        self.addCleanup(baseline.doCleanups)
        plain = baseline.invoke(ASK, ANSWER)
        self.assertEqual(events, [dict(plain[0], native_line=2), dict(plain[1], native_line=4)])
        for key in ("events", "body_bytes"):
            self.assertEqual(self.report[key], baseline.report[key])
        types = [row["type"] for row in rows]
        expected = {typ: types.count(typ) for typ in load_producer().SKIP_TYPES}
        self.assertEqual(self.report["skipped"], expected)
        self.assertEqual(self.report["skipped_queue"], expected["queue-operation"])
        for marker in markers:
            self.assertNotIn(marker, json.dumps(self.report))
            for path in self.output.rglob("*"):
                if path.is_file():
                    self.assertNotIn(marker.encode(), path.read_bytes(), path)

    def test_skip_exchange(self):
        self.assert_skipped_exchange(
            [ATTACHMENT, PROGRESS, SUMMARY, PROGRESS],
            ["skip-note.txt", "skip-attachment-body", "skip-progress-body", "skip-summary-body"])

    def test_skip_history_and_system(self):
        self.assert_skipped_exchange(
            [HISTORY, SYSTEM_NOTE, dict(QUEUE, operation="dequeue")],
            ["skip-history-body", "skip-system-body"])

    def test_error_system_not_skipped(self):
        row = dated("system", level="error", subtype="api_error", content="skip-error-system-body")
        condense = load_producer().condense
        state = condense.DiskState(":memory:")
        self.addCleanup(state.db.close)
        self.assertTrue(list(condense.events(row, "claude", state)))
        report = self.invoke(ASK, row, reason="unsupported_record")
        self.assertRegex(report["at"], r"^validate_blocks:[1-9]\d*$")
        self.assertEqual(report["record_type"], "system")
        self.assertEqual(report["record_shape"], dict(has_timestamp=True, has_message=False,
                                                      has_content_key=True))
        self.assertNotIn("skip-error-system-body", json.dumps(report))
        self.assertEqual(report["skipped"]["system"], 0)

    def test_attachment_media(self):
        marker = "data:" + "image/" + "png;base64,AAAA"
        report = self.invoke(ASK, dated("attachment", attachment=dict(type="file"), rendered=marker),
                             reason="media")
        self.assertEqual(report["record_type"], "attachment")
        self.assertNotIn(marker, json.dumps(report))
        self.assertEqual(report["skipped"]["attachment"], 0)

    def test_unlisted_type_holds(self):
        report = self.invoke(ASK, PROGRESS, dated("error", content="skip-error-body"),
                             reason="unsupported_record")
        self.assertRegex(report["at"], r"^validate_blocks:[1-9]\d*$")
        self.assertEqual(report["record_type"], "error")
        self.assertNotIn("skip-error-body", json.dumps(report))
        self.assertNotIn("error", report["skipped"])
        self.assertEqual(report["skipped"]["progress"], 1)

    def test_queue_native(self):
        row = dict(QUEUE, operation="popAll", isSidechain=True, agentId="a")
        condense = load_producer().condense
        state = condense.DiskState(":memory:")
        self.addCleanup(state.db.close)
        self.assertEqual(list(condense.events(row, "claude", state)), [])
        self.invoke(ASK, row, ANSWER, child=True)
        self.assertEqual(self.report["skipped_queue"], 1)

    def assert_queue_hold(self, candidate, reason):
        producer = load_producer()
        with patch.object(producer.domain_source, "decoded_lines", return_value=[json.dumps(candidate).encode()]):
            with self.assertRaisesRegex(producer.Hold, f"^{reason}$"):
                producer.project(dict(as_of=END, is_native=False), dict(src="main.jsonl"),
                                 dict(session_id="main"), "/sample", dict(skipped_queue=0))

    def test_queue_selector_drift(self):
        with patch.object(load_producer().condense, "events", return_value=iter([("owner",)])):
            self.assert_queue_hold(dict(QUEUE, operation="enqueue"), "unsupported_record")

    def test_queue_holds(self):
        row = dict(QUEUE, operation="enqueue")
        cases = [
            (QUEUE, "unsupported_record"),
            (dict(row, operation="clear"), "unsupported_record"),
            (dict(row, operation=[]), "unsupported_record"),
            (dict(row, message={}), "unsupported_record"),
            (dict(row, content=None), "unsupported_record"),
            (dict(row, content=["text"]), "unsupported_record"),
            (dict(row, content=[{}]), "unsupported_record"),
            (dict(row, content=[dict(type="text", text=5)]), "unsupported_record"),
            (dict(row, content=[dict(type="future")]), "unsupported_record"),
            (dict(row, content=[dict(type="image")]), "media"),
            (dict(row, content=[dict(type="text", text="x", refused=True)]), "refused_span"),
            (dict(type="queue-operation", operation="enqueue", sessionId="main"), "unsupported_record"),
            (dict(type="queue-operation", operation="enqueue", session_id="main", timestamp=STAMP),
             "unsupported_record"),
            (dict(row, sessionId="other"), "identity"),
            (dict(row, timestamp=END), "cutoff"),
            (dict(row, cwd="/elsewhere"), "other_cwd"),
            (dict(row, truncated=True), "refused_span"),
            (dict(row, content="data:image/png"), "media"),
        ]
        for candidate, reason in cases:
            with self.subTest(candidate=candidate):
                self.assert_queue_hold(candidate, reason)

    def test_bounded_blob(self):
        events = self.invoke(ASK, BLOB, BLOB, ANSWER)
        self.assertEqual([e["native_line"] for e in events], [1, 4])

    def test_trailing_blob(self):
        self.invoke(ASK, BLOB, reason="uncertainty")

    def test_trailing_even_if_flags_cleared(self):
        def clear(unit):
            unit.update(uncertainty=[])
            unit["copies"][0].update(uncertainty=[])
        self.invoke(ASK, BLOB, mutate=clear, reason="blob")

    def test_adjudicate(self):
        self.invoke(ASK, mutate=lambda u: u["copies"][0].update(adjudicate_lines=[1]), reason="adjudicate")

    def test_credential(self):
        body = "garden " + "AI" + "za" + "Z"*35
        report = self.invoke(message("user", body), reason="aiza")
        self.assertEqual(report["events"], 1)
        self.assertNotIn(body, json.dumps(report))

    def test_step_system(self):
        # A non-error system row is skipped. This sample is the error-level row that still reaches validation.
        report = self.invoke(ASK, dict(ANSWER, type="system", level="error"), reason="unsupported_record")
        self.assertRegex(report["at"], r"^validate_blocks:[1-9]\d*$")
        self.assertEqual(report["record_type"], "system")
        self.assertEqual(report["record_shape"], dict(has_timestamp=True, has_message=True,
                                                      has_content_key=True))

    def assert_diagnostic_hold(self, typ, expected=None):
        marker = "private-row-body"
        report = self.invoke(ASK, dated(typ, content=marker), reason="unsupported_record")
        self.assertEqual(report["at"], "validate_blocks:227")
        self.assertFalse(report["admitted"])
        self.assertNotIn(typ, report["skipped"])
        self.assertNotIn(marker, json.dumps(report))
        self.assertEqual(list(self.output.parent.iterdir()), [])
        self.assertEqual(report["record_type"], expected or typ)
        return report

    def test_skip_api_requests(self):
        self.assert_skipped_exchange([
            dated("api-request-shape", shapeHash="a"*16),
            dated("api-request", shapeHash="b"*128, requestDigest="sha256:" + "c"*64,
                  querySource="synthetic_source")], ["synthetic_source"])
        self.assertEqual(self.count_holds([self.report]), {"histogram": {}})

    def test_structural_shape_admission(self):
        marker = "SyntheticNode_7.:/+-"
        shape = {"_item.name:1-": [1, -2.5, True, None, {"id": marker}, ""]}
        self.assert_skipped_exchange([
            dated("api-request-shape", shapeHash="a"*16, version="1.23.4", shape=shape),
            dated("api-request-shape", shape={}, version="123456.2.3+" + "A.0"*8),
        ], [marker])

    def test_structural_shape_limits(self):
        producer = load_producer()
        deep = {"id": "x"*64}
        for _ in range(6):
            deep = [deep]
        exact = {"abcd": ["x"*64]*978}
        self.assertEqual(len(json.dumps(exact, separators=(",", ":"))), 65536)
        for shape in ({"x"*64: deep}, exact, {"items": [0]*4096}):
            producer.validate_api_request(dated("api-request-shape", shape=shape))

    def test_structural_shape_rules(self):
        cases = [
            ([], "not_object"), ({"n": [[[[[[[[]]]]]]]]}, "depth"),
            ({"abcde": ["x"*64]*978}, "size"), ({"items": [0]*4097}, "list_length"),
            ({"items": [{"bad name": 1}]}, "key_name"), ({"x"*65: 0}, "key_name"),
            ({"n": float("inf")}, "leaf_type"),
            ({"n": ["hidden words"]}, "leaf_text"), ({"n": 'hidden"quote'}, "leaf_text"),
            ({"n": "x"*65}, "leaf_text"),
        ]
        for i, (shape, rule) in enumerate(cases):
            with self.subTest(case=i, rule=rule):
                row = dated("api-request-shape", shape=shape, version="1.0-beta")
                # The source reader rejects literal Infinity. A JSON exponent can still overflow binary64.
                report = self.invoke(ASK, row, reason="unsupported_record", flags=["--name-api-fields"],
                                     encode_row=lambda r: json.dumps(r).replace("Infinity", "1e999"))
                expected = [dict(key="shape", kind="shape_rule", shape=rule)]
                if rule == "leaf_text":
                    cause = {"hidden words": "char:space", 'hidden"quote': "char:dquote",
                             "x"*65: "len:65-128"}
                    leaf = shape["n"]
                    token = cause[leaf[0] if isinstance(leaf, list) else leaf]
                    expected[:0] = [dict(key="shape", kind="shape_leaf", shape=t)
                                    for t in sorted([token, "leaves:1", "bytes:0-65536", "depth:1-8"])]
                self.assertEqual(report["api_fields"], expected)
                counts = self.count_holds([report], "--name-api-fields")
                self.assertEqual(counts["api_fields"],
                                 {f"shape|{f['kind']}|{f['shape']}": 1 for f in expected})
                output = json.dumps([report, counts])
                self.assertFalse(any(s in output for s in ("hidden", "bad name", "x"*64, "1.0-beta")))

    def test_shape_leaf_classes(self):
        for items, tokens in [
            (["a b", {"x": "|"}], ["char:space", "char:pipe", "leaves:2-15"]),
            (["a |", "ok"], ["char:space", "char:pipe", "leaves:1"]),
            (["a"*70], ["len:65-128", "leaves:1"]),
            (["é", "\t", "\x7f"], ["char:non_ascii", "char:control", "leaves:2-15"]),
            (["x"*129]*16, ["len:129-1024", "leaves:16-128"]),
            (["x"*1025] + ["|"]*128, ["char:pipe", "len:1025+", "leaves:129+"]),
        ]:
            with self.subTest(tokens=tokens):
                row = dated("api-request-shape", shape={"n": items})
                plain = self.invoke(ASK, row, reason="unsupported_record")
                # Complete default stdout on db80781f, including the newline.
                self.assertEqual(hashlib.sha256(self.stdout).hexdigest(),
                                 "de53ba76fdeef7e351a80d1194734442bd8f5d72e2845c540383b048a7c92726")
                named = self.invoke(ASK, row, reason="unsupported_record", flags=["--name-api-fields"])
                expected = [dict(key="shape", kind="shape_leaf", shape=t) for t in sorted(tokens + ["bytes:0-65536", "depth:1-8"])]
                expected.append(dict(key="shape", kind="shape_rule", shape="leaf_text"))
                self.assertEqual(named.pop("api_fields"), expected)
                self.assertEqual(named, plain)

    def test_shape_leaf_bounds(self):
        producer = load_producer()
        marker = "SyntheticMarker"

        def nested(depth):
            tail = 0
            for _ in range(depth - 2):  # root object and outer list already count
                tail = [tail]
            return tail

        for case, tail, expected in [
            ("100 KiB", "x"*102400, {"len:1025+", "leaves:2-15", "bytes:65537-262144", "depth:1-8"}),
            ("5 MiB", "x"*(5 << 20), {"walk:size", "bytes:4194305+", "depth:1-8"}),
            ("escaped", "\t"*32768, {"char:control", "len:1025+", "leaves:2-15",
                                     "bytes:65537-262144", "depth:1-8"}),
            ("depth 12", nested(12), {"leaves:1", "bytes:0-65536", "depth:9-16"}),
            ("depth 40", nested(40), {"walk:depth", "bytes:0-65536", "depth:33+"}),
            ("long list", [0]*70000, {"walk:list_length", "bytes:0-65536", "depth:1-8"}),
        ]:
            with self.subTest(case=case):
                row = dated("api-request-shape", shape={marker: [marker + " ", tail]})
                report = producer.add_api_fields(dict(held="unsupported_record", at="validate_api_request:527",
                                                      record_type=row["type"]), row)
                counts = list(producer.api_field_counts(report))
                self.assertNotIn(marker, json.dumps([report, counts]))
                self.assertCountEqual(counts, ["shape|shape_rule|leaf_text"] +
                                      ["shape|shape_leaf|" + t for t in expected | {"char:space"}])

    def test_shape_leaf_exact_limits(self):
        producer = load_producer()
        for size, bucket in [(65536, "0-65536"), (65537, "65537-262144"),
                             (262144, "65537-262144"), (262145, "262145-1048576"),
                             (1048576, "262145-1048576"), (1048577, "1048577-4194304"),
                             (4194304, "1048577-4194304")]:
            with self.subTest(size=size):
                shape = {"x": " "*(size - 8)}
                self.assertEqual(producer.shape_leaf_classes(shape),
                                 {"char:space", "len:1025+", "leaves:1", "bytes:" + bucket, "depth:1-8"})
        tail = [" "]*65536
        for _ in range(30):
            tail = [tail]
        self.assertEqual(producer.shape_leaf_classes({"x": tail}),
                         {"char:space", "leaves:129+", "bytes:262145-1048576", "depth:17-32"})

    def test_shape_leaf_counts_closed(self):
        producer = load_producer()
        field = dict(key="shape", kind="shape_leaf", shape="char:space")
        row = dict(held="unsupported_record", at="validate_api_request:527",
                   record_type="api-request-shape", api_fields=[field])
        self.assertEqual(list(producer.api_field_counts(row)), ["shape|shape_leaf|char:space"])
        for bad in (dict(row, record_type="api-request"), dict(row, api_fields=[dict(field, key="version")]),
                    dict(row, api_fields=[dict(field, shape="char:unknown")])):
            with self.assertRaises(producer.Hold):
                list(producer.api_field_counts(bad))

    def test_structural_shape_nan(self):
        producer = load_producer()
        row = dated("api-request-shape", shape={"n": float("nan")})
        self.invoke(ASK, row, reason="invalid_or_changed")
        self.assertEqual(producer.valid_shape(row["shape"]), "leaf_type")

    def test_structural_shape_version(self):
        for i, version in enumerate(("1.2.3 beta", "v1", "1..2", "1234567", "1.2.3-"+"a"*25,
                                     "1+_", "1\n", "١", 1)):
            with self.subTest(case=i):
                row = dated("api-request-shape", version=version)
                report = self.invoke(ASK, row, reason="unsupported_record", flags=["--name-api-fields"])
                field, = report["api_fields"]
                self.assertEqual(field["key"], "version")
                self.assertEqual(field["kind"], "pattern_mismatch" if isinstance(version, str) else "not_string")

    def test_structural_shape_counts_closed(self):
        producer = load_producer()
        field = dict(key="shape", kind="shape_rule", shape="depth")
        row = dict(admitted=False, held="unsupported_record", at="validate_api_request:527",
                   record_type="api-request-shape", api_fields=[field])
        self.assertEqual(producer.batch_counts([json.dumps(row)], name_api_fields=True)["api_fields"],
                         {"shape|shape_rule|depth": 1})
        for change in (dict(shape="unknown"), dict(key="shapeHash")):
            row["api_fields"] = [dict(field, **change)]
            with self.assertRaises(producer.Hold):
                producer.batch_counts([json.dumps(row)], name_api_fields=True)

    def test_api_fields_default_bytes(self):
        # SHA-256 of complete synthetic stdout at 1f4af5a3, including the newline.
        for typ, expected in [
            ("api-request", "5c086ade872b4778e137ccc6f94f6338af323e0c142f36e2609750ff006bd732"),
            ("api-request-shape", "de53ba76fdeef7e351a80d1194734442bd8f5d72e2845c540383b048a7c92726"),
        ]:
            row = dated(typ, shapeHash=False)
            plain = self.invoke(ASK, row, reason="unsupported_record")
            self.assertEqual(hashlib.sha256(self.stdout).hexdigest(), expected)
            named = self.invoke(ASK, row, reason="unsupported_record", flags=["--name-api-fields"])
            self.assertEqual(named.pop("api_fields"), [dict(key="shapeHash", kind="not_string", shape="bool")])
            self.assertEqual(named, plain)

    def test_api_fields_shapes(self):
        strings = [("af01", "hex/1-15"), ("sha256:" + "B"*64, "sha256_prefixed/16-128"),
                   ("Z_"*65, "base64url/129+"), ("Z9"*8, "alnum/16-128"),
                   ("private marker", "other/1-15"), ("", "other/0")]
        for typ in ("api-request", "api-request-shape"):
            for value, shape in strings + [(1, "int"), (1.5, "float"), (True, "bool"),
                                           (None, "null"), ([], "list"), ({}, "dict")]:
                row = dated(typ, shapeHash=value, **{"bad-key": {}, "unknown_2": value})
                report = self.invoke(ASK, row, reason="unsupported_record",
                                     flags=[NAME_UNLISTED, "--name-api-fields"])
                string = isinstance(value, str)
                fields = [dict(key="other", kind="unlisted_key", shape=None),
                          dict(key="shapeHash", kind="pattern_mismatch" if string else "not_string", shape=shape),
                          dict(key="unknown_2", kind="unlisted_key", shape=shape if string else None)]
                self.assertEqual(report["api_fields"], fields)
                counts = self.count_holds([report, report], "--name-api-fields")
                self.assertEqual(counts["api_fields"], {
                    f"{f['key']}|{f['kind']}|{f['shape'] or 'null'}": 2 for f in fields})
                if string and value:
                    self.assertNotIn(value, json.dumps([report, counts]))

    def test_api_fields_refuse_labels(self):
        producer = load_producer()
        for change in [dict(key="bad-key"), dict(kind="unknown"), dict(shape="hex/16"),
                       dict(shape="int"), dict(shape=None)]:
            field = dict(key="shapeHash", kind="pattern_mismatch", shape="hex/1-15")
            field.update(change)
            row = dict(admitted=False, held="unsupported_record", at="validate_api_request:527",
                       record_type="api-request", api_fields=[field])
            with self.assertRaises(producer.Hold):
                producer.batch_counts([json.dumps(row)], name_api_fields=True)

    def test_api_fields_admission(self):
        self.invoke(ASK, dated("api-request", shapeHash="b"*16), ANSWER, flags=["--name-api-fields"])
        self.assertNotIn("api_fields", self.report)
        self.assertEqual(self.count_holds([self.report], "--name-api-fields"),
                         {"histogram": {}, "api_fields": {}})

    def test_api_request_closed_fields(self):
        marker = "private row body"
        message = dict(role="user", content=marker)
        for typ in ("api-request-shape", "api-request"):
            cases = [dict(request=dict(messages=[message])), dict(messages=[message]),
                     dict(message=message), dict(content=marker), dict(text=marker),
                     dict(system=marker), dict(tail=marker), dict(keep=1), dict(base=False),
                     dict(params={}), dict(cacheControl={}), dict(unlisted=marker),
                     dict(shapeHash=marker*20), dict(shapeHash=["a"*16]), dict(shapeHash="sha256:bad")]
            if typ == "api-request":
                cases.extend([dict(shape={}), dict(version="1.0"), dict(querySource=marker), dict(querySource="x"*65),
                              dict(requestDigest=marker), dict(querySource={})])
            else:
                cases.extend([dict(querySource="source"), dict(requestDigest="a"*16)])
            for fields in cases:
                with self.subTest(typ=typ, fields=fields):
                    case = ClaudeProducer()
                    case.setUp()
                    self.addCleanup(case.doCleanups)
                    report = case.invoke(ASK, dated(typ, **fields), ANSWER, reason="unsupported_record")
                    self.assertEqual(report["record_type"], typ)
                    self.assertEqual(report["skipped"].get(typ, 0), 0)
                    self.assertNotIn(marker, json.dumps(report))

    def test_api_request_shape_selector_drift(self):
        producer = load_producer()
        marker = "private-shape-body"
        row = dated("api-request-shape", shapeHash="a"*16)
        counts = producer.initial_counts()
        # Today's selector ignores this type. Simulate a future selector emitting an event.
        events = producer.condense.events
        def select(record, harness, state):
            return events(dict(record, type="user", message=dict(content=marker)), harness, state)

        with patch.object(producer.domain_source, "decoded_lines", return_value=[json.dumps(row).encode()]), \
                patch.object(producer.condense, "events", side_effect=select) as selector:
            try:
                producer.project(dict(as_of=END, is_native=False), dict(src="main.jsonl"),
                                 dict(session_id="main"), "/sample", counts)
            except producer.Hold as exc:
                report = dict(admitted=False, held=str(exc), **counts, **producer.diagnostic(exc))
            else:
                self.fail("event-bearing shape must hold")
        selector.assert_called_once()
        self.assertEqual(report["skipped"]["api-request-shape"], 0)
        self.assertNotIn(marker, json.dumps(report))
        self.assertEqual(self.count_holds([report]), {"histogram": {
            "unsupported_record": {"validate_blocks:227": {"api-request-shape": 1}}}})

    def test_diagnostic_data_flow_records(self):
        self.assert_diagnostic_hold("data-flow-records")

    def test_diagnostic_unknown(self):
        report = self.assert_diagnostic_hold("invented-row", "other")
        self.assertNotIn("invented-row", json.dumps(report))

    def count_holds(self, reports, *flags):
        result = subprocess.run([sys.executable, "-I", "-B", CLI, "--counts", *flags],
                                input="".join(json.dumps(r) + "\n" for r in reports),
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.returncode, 0)
        return json.loads(result.stdout)

    def test_name_unlisted_hold(self):
        marker = "private-row-body"
        row = dated("invented-row", content=marker, extra=marker, message=dict(content=marker))
        report = self.invoke(ASK, row, reason="unsupported_record", flags=[NAME_UNLISTED])
        self.assertEqual(report["at"], "validate_blocks:227")
        self.assertEqual(report["record_type"], "invented-row")
        self.assertNotIn(marker, json.dumps(report))
        for flags, label in [((), "other"), ((NAME_UNLISTED,), "invented-row")]:
            counts = self.count_holds([report, report], *flags)
            self.assertEqual(counts, {"histogram": {"unsupported_record": {report["at"]: {label: 2}}}})
            self.assertNotIn(marker, json.dumps(counts))

    def test_name_unlisted_listed(self):
        report = self.invoke(ASK, dated("api-request", content="private-row-body"),
                             reason="unsupported_record", flags=[NAME_UNLISTED])
        self.assertRegex(report["at"], r"^validate_api_request:\d+$")
        self.assertEqual(report["record_type"], "api-request")
        self.assertEqual(self.count_holds([report]), {"histogram": {
            "unsupported_record": {report["at"]: {"api-request": 1}}}})

    def test_name_unlisted_shapes(self):
        for typ in INVALID_TAGS:
            with self.subTest(typ=typ):
                case = ClaudeProducer()
                case.setUp()
                self.addCleanup(case.doCleanups)
                report = case.invoke(ASK, dated(typ), reason="unsupported_record", flags=[NAME_UNLISTED])
                self.assertEqual(report["at"], "validate_blocks:227")
                self.assertEqual(report["record_type"], "other")

    def test_name_unlisted_counts(self):
        site = "validate_blocks:227"
        tags = [*INVALID_TAGS, "a", "b"*40, "invented-2", "api-request", "tool_use"]
        reports = [dict(admitted=False, held="unsupported_record", at=site, record_type=t) for t in tags]
        buckets = {"other": len(INVALID_TAGS), "a": 1, "b"*40: 1, "invented-2": 1,
                   "api-request": 1, "tool_use": 1}
        self.assertEqual(self.count_holds(reports, NAME_UNLISTED),
                         {"histogram": {"unsupported_record": {site: buckets}}})

    def test_closed_record_vocabulary(self):
        producer = load_producer()
        extra = producer.DIAGNOSTIC_ONLY_TYPES
        self.assertIsInstance(extra, frozenset)
        self.assertTrue(extra.isdisjoint(producer.BASE_RECORD_TYPES))
        for typ in extra:
            self.assertRegex(typ, r"^[a-z][a-z0-9-]{0,39}\Z")
            self.assertIn(typ, producer.RECORD_TYPES)

    def test_step_unknown(self):
        report = self.invoke(ASK, dict(ANSWER, type="zzz"), reason="unsupported_record")
        self.assertEqual(report["record_type"], "other")
        self.assertNotIn("zzz", json.dumps(report))
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_step_undated(self):
        def clear(unit):
            unit.update(uncertainty=[])
            unit["copies"][0].update(uncertainty=[])
        report = self.invoke(ASK, dict(type="mode", sessionId="main", extra=True),
                             mutate=clear, reason="unsupported_record")
        self.assertRegex(report["at"], r"^project:[1-9]\d*$")
        self.assertEqual(report["record_shape"], dict(has_timestamp=False, has_message=False,
                                                      has_content_key=False))

    def test_step_image(self):
        report = self.invoke(ASK, message("user", [dict(type="image")]), reason="media")
        self.assertEqual(report["block_type"], "image")
        self.assertEqual(report["record_type"], "user")

    def test_step_batch(self):
        first = self.invoke(ASK, dict(ANSWER, type="system", level="error"), reason="unsupported_record")
        second = ClaudeProducer()
        second.setUp()
        self.addCleanup(second.doCleanups)
        image = second.invoke(ASK, message("user", [dict(type="image")]), reason="media")
        reports = [first, image, first, {"admitted": True}]
        result = subprocess.run([sys.executable, "-I", "-B", CLI, "--counts"],
                                input=b"".join(json.dumps(r).encode() + b"\n" for r in reports),
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"histogram": {
            "unsupported_record": {first["at"]: {"system": 2}},
            "media": {image["at"]: {"user": 1}}}})

    def test_unknown(self):
        self.invoke(ASK, dict(ANSWER, type="unrecognized"), reason="unsupported_record")

    def test_conflict(self):
        self.invoke(ASK, dict(ANSWER, session_id="other"), reason="identity")

    def test_uncertainty(self):
        self.invoke(ASK, mutate=lambda u: u.update(uncertainty=["open_tail"]), reason="uncertainty")

    def test_size(self):
        self.invoke(message("user", "🌷"*75000), reason="size")

    def test_manifest_and_overflow_count_together(self):
        self.invoke(message("user", "x"*299000), reason="size")

    def test_historical_scanner_hold(self):
        script = self.root / "phase2/claude-stages/tool/hotvals.py"
        script.write_text(script.read_text().replace("print(obj if", """if sys.argv[2].endswith('HASHES.json'):
    obj['hot_values'] = 1
print(obj if"""))
        self.versions["hotvals"] = digest(script)
        self.invoke(ASK, reason="hotvals")

    def test_other_cwd(self):
        self.invoke(ASK, dict(ANSWER, cwd="/elsewhere"), reason="other_cwd")

    def test_bad_block(self):
        self.invoke(ASK, message("assistant", [dict(type="text", text="x"), dict(type="future")]),
                    reason="unsupported_block")

    def test_open_call(self):
        call = dict(type="tool_use", id="a", name="lookup", input={})
        self.invoke(ASK, message("assistant", [call]), reason="open_call")

    def test_orphan(self):
        self.invoke(ASK, message("user", [dict(type="tool_result", tool_use_id="lost", content="x")]),
                    reason="orphan")

    def test_media(self):
        self.invoke(ASK, message("user", [dict(type="image")]), reason="media")

    def test_codex_wire_bytes(self):
        # Projected rows of the twelve-record interim synthetic fixture. The
        # separate Codex reader still owns its native parsing and dispatch.
        producer = load_producer()
        item = "response_item"
        rows = [
            (3, item, "t1", "owner", None, "Repeat", None),
            (4, "event_msg", "t1", "owner", None, "Repeat", None),
            (5, item, "t1", "owner", None, "typed\npasted", None),
            (7, item, "t2", "owner", None, "Repeat", None),
            (8, item, "t2", "tool_call", "left", "x", "L"),
            (9, item, "t2", "tool_call", "right", "y", "R"),
            (10, item, "t2", "tool_result", "right", "second", "R"),
            (11, item, "t2", "tool_result", "left", "first", "L"),
            (12, item, "t2", "agent", None, "end", None),
        ]
        links = [(8, "call", "L"), (9, "call", "R"), (10, "result", "R"), (11, "result", "L")]
        src = producer.source_for("fixture", rows, links)
        producer.save(self.root / "source.json", src)
        self.assertEqual([digest(f) for f in producer.pack(self.root, src)], [
            "84486323fa6dfe9cfc026cebb7979bf2483354aecff04b83c57d4ae4f10d7031",
            "2c11895046834cbfd8083da488221134d88522bf99a5951b470a68b6e38362a3",
            "2445f6771a663442b7147d0d8e92d4c2d051861a4451ce1997ba3f1ad7a46ce0",
        ])


if __name__ == "__main__":
    unittest.main()
