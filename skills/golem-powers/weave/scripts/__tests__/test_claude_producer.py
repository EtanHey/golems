"""Exercise the public CLI on two real census passes over a synthetic root."""
from functools import lru_cache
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
TEXT_ASK = message("user", "pick a garden")
SHAPE_LEVELS = 32
SHAPE_BYTES = 1_048_576
BLOB = dict(type="api-request-blob", sessionId="main", message=dict(content="snapshot"))
QUEUE = dict(type="queue-operation", timestamp=STAMP, sessionId="main")
NAME_UNLISTED = "--name-unlisted-types"
# Text spellings of the fixture folder, and originals that must hold however they are mixed.
SPELLINGS = ("/sample/", "/sample//", "//sample", "///sample", "/./sample", "/sample/.", "//./sample/.//")
DOTDOT = ("/a/../sample", "/sample/..", "//a/../sample", "/a/./../sample/", "/a//..//sample/.")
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


@lru_cache(maxsize=1)
def scanner_scripts():
    # Seed the protocol doubles once per worker. Each isolated scanner still
    # counts its own file arguments, without importing the gate to format output.
    scripts = {}
    for name, report in load_producer().privacy_gate.clean_reports("FILE_COUNT").items():
        offset = 1 if name == "residual-count" else 3 if name == "hotvals" else 2
        if name in ("redact-secrets", "residual-count"):
            text, token = str(report), "'FILE_COUNT'"
        else:
            text, token = json.dumps(report), '"FILE_COUNT"'
        scripts[name] = f"""import sys
n = len(sys.argv) - {offset}
print({text!r}.replace({token!r}, str(n)))
"""
    return scripts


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
        for name, script in scanner_scripts().items():
            folder = "phase2/claude-stages/tool" if name in ("shapes", "hotvals") else "pilot/tool"
            path = self.root / folder / (name + ".py")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(script)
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
               encode_row=json.dumps, folders=None, pin_cwd="/sample", tools=None, pin_unit="U0001"):
        path = self.inputs / "main.jsonl"
        if child:
            if parent:
                path.write_text(json.dumps(ASK) + "\n")
            path = self.inputs / "main/subagents/agent-a.jsonl"
            path.parent.mkdir(parents=True)
            rows = [dict(r, isSidechain=True, agentId="a") for r in rows]
        path.write_text("".join(encode_row(row) + "\n" for row in rows))
        config = self.root / "domain"
        config.write_text(json.dumps(dict(schema_version=1, domain="sample", paths=["/sample"],
                                          tools=tools or {}, commands={})))
        for folder, args in [("prior", []), ("domain-out", ["--domain", "sample", "--as-of", END,
                                                           "--domain-config", config])]:
            subprocess.run([sys.executable, "-B", S / "condense.py", "inventory-census",
                            "--mac", prior_mac if folder == "prior" else "M4", "--output-dir", self.root / folder,
                            "--claude-root", self.inputs, *args], capture_output=True, check=True, timeout=10, env={})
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
        info = dict(unit=pin_unit, unit_id=unit["unit_id"], cwd=pin_cwd, domain="sample",
                    inventory=str(inv), coverage_sha256=digest(inv / "coverage.json"),
                    edges_sha256=digest(inv / "edges.jsonl"), prior=str(prior), prior_sha256=digest(prior),
                    scripts={p.name: digest(p) for p in (S / (n+".py") for n in SCRIPTS) if p.exists()},
                    root=str(self.root), scanner_versions=self.versions, index=self.index)
        if folders is not None:
            info["folders"] = folders
        pin.write_text(json.dumps(info))
        result = subprocess.run([sys.executable, "-I", "-B", CLI, *flags, pin, digest(pin), self.output],
                                capture_output=True, timeout=45, env={})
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
        checks = json.loads((self.output / "checks.json").read_bytes())
        self.assertNotIn("moves", checks)
        self.assertNotIn("folder_rows", checks)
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

    def test_larger_shapes_admitted(self):
        deep = 0
        for _ in range(19):
            deep = [deep]
        numbers = {"n": [[123456789]*3000 for _ in range(10)]}
        text = "garden rain " * 25
        rows = [dated("api-request-shape", shape=shape)
                for shape in ({"n": deep}, numbers, {"n": [text]*1000})]
        self.invoke(message("user", text), *rows, ANSWER)
        self.assertEqual(self.report["skipped"]["api-request-shape"], 3)

    def test_shape_structure_budget(self):
        producer = load_producer()
        words = [[f"word{i:04d}" for i in range(3000)] for _ in range(10)]
        keys = {f"word{i:06d}": None for i in range(18750)}
        # One key byte plus 1023 full tokens and a 63-byte tail.
        exact = {"n": ["x"*64]*1023 + ["y"*63, True, None, 42, "garden rain"]}
        for label, shape in [("words", {"n": words}), ("keys", keys),
                             ("one_over", {"nn": exact["n"]})]:
            with self.subTest(case=label):
                self.assertEqual(producer.valid_shape(shape), "size")
        row = dated("api-request-shape", shape=exact)
        self.invoke(message("user", "garden rain"), row, row, ANSWER)
        self.assertEqual(self.report["skipped"]["api-request-shape"], 2)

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
        # Each shape also carries free text the unit shows, so only the named rule can hold it.
        text = TEXT_ASK["message"]["content"]
        deep = text
        for _ in range(SHAPE_LEVELS):
            deep = [deep]
        cases = [
            ([text], "not_object"), ({"n": deep}, "depth"), ({"n": [text] + [0]*4096}, "list_length"),
            ({"items": [{"bad name": text}]}, "key_name"), ({"x"*65: text}, "key_name"),
            ({"n": float("inf"), "t": text}, "leaf_type"), ({"t": text, "n": "x"*SHAPE_BYTES}, "size"),
        ]
        for i, (shape, rule) in enumerate(cases):
            with self.subTest(case=i, rule=rule):
                row = dated("api-request-shape", shape=shape, version="1.0-beta")
                # The source reader rejects literal Infinity. A JSON exponent can still overflow binary64.
                report = self.invoke(TEXT_ASK, row, ANSWER, reason="unsupported_record", flags=["--name-api-fields"],
                                     encode_row=lambda r: json.dumps(r).replace("Infinity", "1e999"))
                self.assertEqual(report["at"], "validate_api_request:527")
                expected = [dict(key="shape", kind="shape_rule", shape=rule)]
                self.assertEqual(report["api_fields"], expected)
                self.assertEqual(report["skipped"]["api-request-shape"], 0)
                counts = self.count_holds([report], "--name-api-fields")
                self.assertEqual(counts["api_fields"],
                                 {f"shape|{f['kind']}|{f['shape']}": 1 for f in expected})
                output = json.dumps([report, counts])
                self.assertFalse(any(s in output for s in ("garden", "bad name", "x"*64, "1.0-beta")))

    def test_shape_walk_exact_limits(self):
        producer = load_producer()

        def nest(levels):
            value = 0
            for _ in range(levels - 1):  # the root object is level 1
                value = [value]
            return {"n": value}

        room = SHAPE_BYTES - len('{"n":""}')
        for i, (shape, failure) in enumerate([
            (nest(32), None), (nest(33), "depth"),
            ({"n": [0]*4096}, None), ({"n": [0]*4097}, "list_length"),
            ({"n": "x"*room}, None), ({"n": "x"*(room + 1)}, "size"),
            # Escapes are charged as json.dumps writes them: two bytes for a tab, six for é.
            ({"n": "\t"*(room // 2)}, None), ({"n": "\t"*(room // 2 + 1)}, "size"),
            ({"n": "é"*(room // 6)}, None), ({"n": "é"*(room // 6 + 1)}, "size"),
        ]):
            with self.subTest(case=i):
                self.assertEqual(producer.valid_shape(shape), failure)
                row = dated("api-request-shape", shape=shape)
                if failure:
                    with self.assertRaisesRegex(producer.Hold, "^unsupported_record$"):
                        producer.validate_api_request(row)
                else:
                    producer.validate_api_request(row)
        texts = set()
        shape = {"a": ["x y", "ok", {"b": "x y", "c": 1.5, "d": None}, "é", True]}
        self.assertIsNone(producer.valid_shape(shape, texts))
        self.assertEqual(texts, {"x y", "é"})
        self.assertEqual(producer.validate_api_request(dated("api-request-shape", shape=shape)),
                         {("shape", "x y"), ("shape", "é")})

    def test_covered_shape_admitted(self):
        marker = "SyntheticNode_7"
        command = {"command": "ls -la\n", "flags": ["sun", "é ü"]}
        call = message("assistant", [dict(type="tool_use", id="a", name="shell", input=command)])
        result = message("user", [dict(type="tool_result", tool_use_id="a", content="sun shine " * 3)])
        thought = "deep private thought"
        answer = message("assistant", [dict(type="thinking", thinking=thought, signature="s"),
                                       dict(type="text", text="rain falls today")])
        shape = {"system": marker, "messages": [
            {"role": "user", "content": [{"type": "text", "text": "pick a garden"}]},
            {"role": "assistant", "content": [{"type": "tool_use", "input": command}]},
            {"role": "user", "content": "sun shine"},  # part of the tool result
            # Thinking text never covers (test_coverage_admission_table), so the shape leaves it out.
            {"role": "assistant", "content": [{"type": "text", "text": "rain falls today"}]}]}
        deep = "a garden"
        for _ in range(SHAPE_LEVELS - 1):  # the root object counts as level one
            deep = [deep]
        rows = [dated("api-request-shape", shapeHash="a"*16, version="2.1.0", shape=shape),
                TEXT_ASK, call, result, dated("api-request-shape", shape=dict(shape, tail=deep)), answer]
        events = self.invoke(*rows)
        baseline = ClaudeProducer()
        baseline.setUp()
        self.addCleanup(baseline.doCleanups)
        plain = baseline.invoke(TEXT_ASK, call, result, answer)
        lines = {1: 2, 2: 3, 3: 4, 4: 6}
        self.assertEqual(events, [dict(e, native_line=lines[e["native_line"]]) for e in plain])
        for key in ("events", "body_bytes", "excluded_reasoning"):
            self.assertEqual(self.report[key], baseline.report[key])
        self.assertEqual(self.report["skipped"]["api-request-shape"], 2)
        for value in (marker, thought):
            self.assertNotIn(value, json.dumps(self.report))
            for path in self.output.rglob("*"):
                if path.is_file():
                    self.assertNotIn(value.encode(), path.read_bytes(), path)

    def test_short_token_shape_limits_hold(self):
        # Short tokens still obey list, depth and byte limits.
        words = [f"w{i}" for i in range(5000)]
        word = "w0"
        for _ in range(SHAPE_LEVELS):
            word = [word]
        for shape, rule in [({"m": words}, "list_length"), ({"m": word}, "depth"),
                            ({f"k{i}": words[:4000] for i in range(36)}, "size")]:
            with self.subTest(rule=rule):
                row = dated("api-request-shape", shape=shape)
                report = self.invoke(ASK, row, ANSWER, reason="unsupported_record", flags=["--name-api-fields"])
                self.assertEqual(report["at"], "validate_api_request:527")
                self.assertEqual(report["api_fields"], [dict(key="shape", kind="shape_rule", shape=rule)])
                self.assertEqual(report["skipped"]["api-request-shape"], 0)

    def test_skipped_row_text_covers_nothing(self):
        # The marker is the only uncovered string, so counting a skipped row's text as shown admits the unit.
        marker = "private uncovered marker"
        shape = dated("api-request-shape", shape={"messages": [{"content": "pick a garden"}], "system": marker})
        for label, carrier in [("queue", dict(QUEUE, operation="enqueue", content=marker)),
                               ("attachment", dated("attachment", attachment=dict(type="file", content=marker)))]:
            with self.subTest(carrier=label):
                case = ClaudeProducer()
                case.setUp()
                self.addCleanup(case.doCleanups)
                report = case.invoke(TEXT_ASK, carrier, shape, ANSWER, reason="uncovered_text",
                                     flags=["--name-api-fields"])
                self.assertEqual(report["api_fields"],
                                 [dict(key="shape", kind="shape_leaf", shape=t) for t in ("char:space", "leaves:1")]
                                 + [dict(key="shape", kind="shape_rule", shape="uncovered_text")])
                self.assertEqual(report["skipped"]["api-request-shape"], 1)
                self.assertNotIn("marker", json.dumps(report))
        # Control: the same marker in a projected record covers the shape.
        case = ClaudeProducer()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.invoke(TEXT_ASK, shape, message("assistant", marker))
        self.assertEqual(case.report["skipped"]["api-request-shape"], 1)

    def test_thinking_sibling_text_covers_nothing(self):
        # The selector prefers a thinking block's text over its thinking, and the projection drops the block.
        marker = "hidden marker"
        shape = dated("api-request-shape", shape={"t": marker})
        for label, block, reason, site in [
                ("text", dict(type="thinking", thinking="other", text=marker),
                 "unsupported_block", "validate_blocks"),
                ("empty_refusal", dict(type="thinking", thinking=marker, refusal=""),
                 "unsupported_block", "validate_blocks"),
                ("nonempty_refusal", dict(type="thinking", thinking=marker, refusal="declined"),
                 "refused_span", "intact")]:
            with self.subTest(sibling=label):
                case = ClaudeProducer()
                case.setUp()
                self.addCleanup(case.doCleanups)
                report = case.invoke(ASK, shape, message("assistant", [block, dict(type="text", text="rain")]),
                                     reason=reason)
                self.assertRegex(report["at"], rf"^{site}:\d+$")
                self.assertEqual(report["block_type"], "thinking")
                self.assertNotIn("marker", case.stdout.decode())
        # Controls (without the sibling, and the marker in thinking alone): test_coverage_admission_table.

    def test_coverage_admission_table(self):
        # Coverage comes only from text a reader is shown. The projection excludes thinking.
        marker = "hidden marker"
        deep = marker
        for _ in range(SHAPE_LEVELS - 1):
            deep = [deep]
        shape = dated("api-request-shape", shape={"t": deep})
        for label, blocks, reason in [
                ("visible", [dict(type="thinking", thinking="other"), dict(type="text", text=f"a {marker} here")],
                 None),
                ("thinking_only", [dict(type="thinking", thinking=f"a {marker} here"), dict(type="text", text="rain")],
                 "uncovered_text"),
                ("absent", [dict(type="thinking", thinking="other"), dict(type="text", text="rain")],
                 "uncovered_text")]:
            with self.subTest(case=label):
                case = ClaudeProducer()
                case.setUp()
                self.addCleanup(case.doCleanups)
                case.invoke(ASK, shape, message("assistant", blocks), reason=reason)
                self.assertEqual(case.report["skipped"]["api-request-shape"], 1)
                self.assertEqual(case.report["excluded_reasoning"], 1)
                if reason:
                    self.assertRegex(case.report["at"], r"^covered:\d+$")
                    self.assertNotIn("marker", case.stdout.decode())
                    self.assertEqual(list(case.output.parent.iterdir()), [])

    def test_uncovered_text_site_pair_counts(self):
        # Only the coverage check holds with uncovered_text, and it holds with nothing else.
        producer = load_producer()
        genuine = self.invoke(ASK, dated("api-request-shape", shape={"n": ["a b"]}), reason="uncovered_text")
        self.assertEqual(self.count_holds([genuine]),
                         {"histogram": {"uncovered_text": {genuine["at"]: {"api-request-shape": 1}}}})
        self.assertEqual(self.count_holds([genuine], "--name-api-fields")["api_fields"], {})
        impossible = dict(admitted=False, held="uncovered_text", at="validate_api_request:527",
                          record_type="api-request-shape")
        for bad in (impossible, dict(genuine, held="unsupported_record")):
            for flags in ((), ("--name-api-fields",)):
                with self.subTest(at=bad["at"], held=bad["held"], flags=flags):
                    with self.assertRaises(producer.Hold):
                        producer.batch_counts([json.dumps(bad)], name_api_fields=bool(flags))
                    result = subprocess.run([sys.executable, "-I", "-B", CLI, "--counts", *flags],
                                            input=json.dumps(bad) + "\n", capture_output=True, text=True,
                                            timeout=10, env={"PATH": "/usr/bin:/bin"})
                    self.assertEqual(result.stderr, "")
                    self.assertEqual(result.returncode, 2, result.stdout)
                    self.assertEqual(json.loads(result.stdout)["held"], "scope")

    def test_uncovered_shape_holds(self):
        marker = "private uncovered marker"
        # Text that only a skipped row carries covers nothing.
        rows = [TEXT_ASK, dict(QUEUE, operation="enqueue", content=marker),
                dated("attachment", attachment=dict(type="file", content=marker)),
                dated("api-request-shape", shape={"messages": [{"content": "pick a garden"}], "system": marker,
                                                  "note": "garden\tpath", "more": "pick a garden!"}),
                ANSWER]
        plain = self.invoke(*rows, reason="uncovered_text")
        self.assertRegex(plain["at"], r"^covered:[1-9]\d*$")
        self.assertEqual(plain["record_type"], "api-request-shape")
        self.assertEqual(plain["skipped"]["api-request-shape"], 1)
        self.assertEqual(plain["events"], 2)
        named = self.invoke(*rows, reason="uncovered_text", flags=["--name-api-fields"])
        tokens = ["char:control", "char:exclam", "char:space", "leaves:2-15"]
        self.assertEqual(named.pop("api_fields"),
                         [dict(key="shape", kind="shape_leaf", shape=t) for t in tokens]
                         + [dict(key="shape", kind="shape_rule", shape="uncovered_text")])
        self.assertEqual(named, plain)
        counts = self.count_holds([plain, plain], "--name-api-fields")
        self.assertEqual(counts["histogram"], {"uncovered_text": {plain["at"]: {"api-request-shape": 2}}})
        self.assertEqual(counts["api_fields"], {})
        named = self.invoke(*rows, reason="uncovered_text", flags=["--name-api-fields"])
        counts = self.count_holds([named], "--name-api-fields")
        self.assertEqual(counts["api_fields"], {f"shape|shape_leaf|{t}": 1 for t in tokens}
                         | {"shape|shape_rule|uncovered_text": 1})
        output = json.dumps([plain, named, counts]) + self.stdout.decode()
        for value in ("private", "marker", "garden", "path"):
            self.assertNotIn(value, output)
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_covered_shape_envelope(self):
        shape = {"t": "pick a garden"}
        for fields, reason in [(dict(sessionId="other"), "identity"), (dict(agentId="a"), "identity"),
                               (dict(cwd="/elsewhere"), "other_cwd"), (dict(timestamp=END), "cutoff"),
                               (dict(shapeHash="sha256:bad"), "unsupported_record"),
                               (dict(system="pick a garden"), "unsupported_record")]:
            with self.subTest(fields=fields):
                case = ClaudeProducer()
                case.setUp()
                self.addCleanup(case.doCleanups)
                row = dict(dated("api-request-shape", shape=shape), **fields)
                report = case.invoke(TEXT_ASK, row, ANSWER, reason=reason)
                self.assertEqual(report["skipped"]["api-request-shape"], 0)
                self.assertEqual(report["record_type"], "api-request-shape")

    def test_uncovered_leaf_classes(self):
        for items, tokens in [
            (["a b", {"x": "|"}], ["char:space", "char:pipe", "leaves:2-15"]),
            (["a |", "ok"], ["char:space", "char:pipe", "leaves:1"]),
            (["a"*70], ["len:65-128", "leaves:1"]),
            (["é", "\t", "\x7f"], ["char:non_ascii", "char:control", "leaves:2-15"]),
            ([f"{i:02d}" + "x"*129 for i in range(16)], ["len:129-1024", "leaves:16-128"]),
            (["x"*1025] + ["|"*(i + 1) for i in range(128)],
             ["char:pipe", "len:1025+", "len:65-128", "leaves:129+"]),
        ]:
            with self.subTest(tokens=tokens):
                row = dated("api-request-shape", shape={"n": items})
                plain = self.invoke(ASK, row, reason="uncovered_text")
                named = self.invoke(ASK, row, reason="uncovered_text", flags=["--name-api-fields"])
                expected = [dict(key="shape", kind="shape_leaf", shape=t) for t in sorted(tokens)]
                expected.append(dict(key="shape", kind="shape_rule", shape="uncovered_text"))
                self.assertEqual(named.pop("api_fields"), expected)
                self.assertEqual(named, plain)

    def test_shape_leaf_counts_closed(self):
        producer = load_producer()
        leaf = dict(key="shape", kind="shape_leaf", shape="char:space")
        rule = dict(key="shape", kind="shape_rule", shape="uncovered_text")
        row = dict(held="uncovered_text", at="covered:1", record_type="api-request-shape", api_fields=[leaf, rule])
        self.assertEqual(list(producer.api_field_counts(row)),
                         ["shape|shape_leaf|char:space", "shape|shape_rule|uncovered_text"])
        site = dict(held="unsupported_record", at="validate_api_request:527")
        for bad in (dict(row, record_type="api-request"), dict(row, api_fields=[dict(leaf, key="version")]),
                    dict(row, api_fields=[dict(leaf, shape="char:unknown")]), dict(row, held="unsupported_record"),
                    dict(row, at="validate_api_request:527"), dict(row, **site), dict(row, **site, api_fields=[rule]),
                    dict(row, api_fields=[dict(rule, shape="depth")]),
                    dict(row, api_fields=[dict(key="shapeHash", kind="pattern_mismatch", shape="hex/1-15")]),
                    *(dict(row, api_fields=[dict(leaf, shape=old)])
                      for old in ("bytes:0-65536", "depth:1-8", "walk:size")),
                    dict(row, **site, api_fields=[dict(rule, shape="leaf_text")])):
            with self.subTest(bad=bad), self.assertRaises(producer.Hold):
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
                     dict(system=marker), dict(tail=marker), dict(keep=True), dict(base=False),
                     dict(params=[]), dict(cacheControl={}), dict(unlisted=marker),
                     dict(shapeHash=marker*20), dict(shapeHash=["a"*16]), dict(shapeHash="sha256:bad")]
            if typ == "api-request":
                cases.extend([dict(shape={}), dict(version="v1"), dict(querySource=marker), dict(querySource="x"*65),
                              dict(requestDigest=marker), dict(querySource={})])
            else:
                cases.extend([dict(querySource="source"), dict(requestDigest="a"*16), dict(keep=1), dict(params={}),
                              dict(shape=[])])
            for fields in cases:
                with self.subTest(typ=typ, fields=fields):
                    case = ClaudeProducer()
                    case.setUp()
                    self.addCleanup(case.doCleanups)
                    report = case.invoke(ASK, dated(typ, **fields), ANSWER, reason="unsupported_record")
                    self.assertEqual(report["record_type"], typ)
                    self.assertEqual(report["skipped"].get(typ, 0), 0)
                    self.assertNotIn(marker, json.dumps(report))

    def test_api_request_new_format(self):
        # Every listed field at once, with shown free text in each walked field.
        text = TEXT_ASK["message"]["content"]
        marker = "SyntheticNode_7"
        request = dated("api-request", shapeHash="a"*16, requestDigest="b"*64, id="req_-" + "Z"*11, base="b"*128,
                        version="2.1.0", querySource="agent:custom:one", keep=0, echoWireToolInputs=False,
                        cacheControl=[{"type": marker, "note": text}], tail=[{"role": "user", "content": text}, []],
                        params={"max": 5, "system": [{"text": text}]}, thread={"n": None, "t": text})
        shape = dated("api-request-shape", shape={"tools": [{"$schema": "https://json-schema.org/draft/2020-12/schema"}]})
        self.assertEqual(len(self.invoke(TEXT_ASK, request, shape, ANSWER)), 2)
        self.assertEqual(self.report["skipped"]["api-request"], 1)
        self.assertEqual(self.report["skipped"]["api-request-shape"], 1)
        for path in self.output.rglob("*"):
            if path.is_file():
                self.assertNotIn(marker.encode(), path.read_bytes(), path)

    def test_api_request_field_rules(self):
        producer = load_producer()
        token = [("x"*15, "pattern_mismatch", "alnum/1-15"), ("x"*129, "pattern_mismatch", "alnum/129+"),
                 ("x"*15 + ":", "pattern_mismatch", "other/16-128"), (1, "not_string", "int")]
        cases = {
            "id": token, "base": token,
            "version": [("v1", "pattern_mismatch", "alnum/1-15"), (1, "not_string", "int")],
            "querySource": [(":a", "pattern_mismatch", "other/1-15"), ("a b", "pattern_mismatch", "other/1-15"),
                            ("a"*65, "pattern_mismatch", "hex/16-128"), (True, "not_string", "bool")],
            "keep": [(True, "not_int", "bool"), (1.0, "not_int", "float"), ("1", "not_int", "string"),
                     (None, "not_int", "null"), ([], "not_int", "list")],
            "echoWireToolInputs": [(0, "not_bool", "int"), (1, "not_bool", "int"), ("true", "not_bool", "string"),
                                   (None, "not_bool", "null"), ({}, "not_bool", "dict")],
            **{key: [(bad, "shape_rule", "not_list") for bad in ({}, "ab", None, 1)] for key in ("cacheControl", "tail")},
            **{key: [(bad, "shape_rule", "not_object") for bad in ([], "ab", None, 1)] for key in ("params", "thread")},
        }
        for key, bads in cases.items():
            for bad, kind, shape in bads:
                with self.subTest(key=key, bad=bad):
                    row = dated("api-request", **{key: bad})
                    with self.assertRaisesRegex(producer.Hold, "^unsupported_record$"):
                        producer.validate_api_request(row)
                    self.assertEqual(producer.add_api_fields({}, row)["api_fields"],
                                     [dict(key=key, kind=kind, shape=shape)])
        # The CLI names every failure of one record, in closed classes, and counts them.
        for i in range(2):
            bad = {key: values[i] for key, values in cases.items()}
            row = dated("api-request", unlisted="private marker", **{key: value for key, (value, _, _) in bad.items()})
            report = self.invoke(ASK, row, reason="unsupported_record", flags=["--name-api-fields"])
            expected = [dict(key=key, kind=kind, shape=shape) for key, (_, kind, shape) in bad.items()]
            expected.append(dict(key="unlisted", kind="unlisted_key", shape="other/1-15"))
            self.assertEqual(report["api_fields"], sorted(expected, key=lambda f: f["key"]))
            self.assertNotIn("private", self.stdout.decode())
            self.assertEqual(self.count_holds([report], "--name-api-fields")["api_fields"],
                             {f"{f['key']}|{f['kind']}|{f['shape']}": 1 for f in expected})
        report = self.invoke(ASK, dated("api-request-shape", shape=[]), reason="unsupported_record",
                             flags=["--name-api-fields"])
        self.assertEqual(report["api_fields"], [dict(key="shape", kind="shape_rule", shape="not_object")])

    def test_walked_schema_key(self):
        # Only $schema, and only inside shape.
        producer = load_producer()
        roots = {"cacheControl": list, "tail": list, "params": dict, "thread": dict}
        producer.validate_api_request(dated("api-request-shape", shape={"$schema": "a", "n": [{"$schema": "a"}]}))
        rows = [("shape", dated("api-request-shape", shape={"n": [{key: "a"}]}))
                for key in ("$ref", "$", "$schema2", "$Schema", "$schema\n", "a$schema")]
        rows += [(key, dated("api-request", **{key: [{"$schema": "a"}] if root is list else {"$schema": "a"}}))
                 for key, root in roots.items()]
        for key, row in rows:
            with self.subTest(row=row):
                with self.assertRaisesRegex(producer.Hold, "^unsupported_record$"):
                    producer.validate_api_request(row)
                self.assertEqual(producer.add_api_fields({}, row)["api_fields"],
                                 [dict(key=key, kind="shape_rule", shape="key_name")])
        for key, row in (rows[0], rows[-1]):
            report = self.invoke(ASK, row, reason="unsupported_record", flags=["--name-api-fields"])
            self.assertEqual(report["api_fields"], [dict(key=key, kind="shape_rule", shape="key_name")])

    def test_walked_text_needs_coverage(self):
        marker = "hidden marker"
        fields = {"cacheControl": [marker], "tail": [{"t": marker}], "params": {"t": [marker]}, "thread": {"t": marker}}
        thinking = message("assistant", [dict(type="thinking", thinking=marker), dict(type="text", text="rain")])

        def named(keys):
            return [dict(key=key, kind=kind, shape=shape) for key in sorted(keys)
                    for kind, shape in (("shape_leaf", "char:space"), ("shape_leaf", "leaves:1"),
                                        ("shape_rule", "uncovered_text"))]
        for key, value in fields.items():
            for label, answer in (("absent", ANSWER), ("thinking_only", thinking)):
                with self.subTest(key=key, case=label):
                    report = self.invoke(ASK, dated("api-request", **{key: value}), answer, reason="uncovered_text",
                                         flags=["--name-api-fields"])
                    self.assertRegex(report["at"], r"^covered:\d+$")
                    self.assertEqual(report["record_type"], "api-request")
                    self.assertEqual(report["api_fields"], named([key]))
                    self.assertNotIn("marker", self.stdout.decode())
        # One hold can span both record types, and the counts accept it.
        rows = [dated("api-request", **fields), dated("api-request-shape", shape={"t": marker})]
        report = self.invoke(ASK, *rows, ANSWER, reason="uncovered_text", flags=["--name-api-fields"])
        self.assertEqual(report["record_type"], "api-request-shape")
        self.assertEqual(report["api_fields"], named([*fields, "shape"]))
        self.assertEqual(len(self.count_holds([report], "--name-api-fields")["api_fields"]), 15)
        # Control: shown text covers every field.
        self.invoke(ASK, *rows, message("assistant", marker))

    def test_walked_fields_share_budgets(self):
        producer = load_producer()
        words = ["x"*64]*512  # half the structure budget
        # Numbers use only the overall budget: 17 bytes each with the comma.
        numbers = [[10**15]*4000]*8
        self.assertTrue(SHAPE_BYTES // 2 < 17*4000*8 < SHAPE_BYTES)
        roots = {"cacheControl": list, "tail": list, "params": dict, "thread": dict}
        for label, value in (("structure", words), ("bytes", numbers)):
            fields = {key: value if root is list else {"n": value} for key, root in roots.items()}
            for key in fields:
                producer.validate_api_request(dated("api-request", **{key: fields[key]}))
            for first, second in (("cacheControl", "params"), ("params", "thread"), ("tail", "thread")):
                with self.subTest(budget=label, pair=(first, second)):
                    row = dated("api-request", **{second: fields[second], first: fields[first]})
                    with self.assertRaisesRegex(producer.Hold, "^unsupported_record$"):
                        producer.validate_api_request(row)
                    # The walk order is fixed, so the same field is named on every run.
                    self.assertEqual(producer.add_api_fields({}, row)["api_fields"],
                                     [dict(key=second, kind="shape_rule", shape="size")])
        # Exactly the structure budget across two fields passes. One byte more holds.
        producer.validate_api_request(dated("api-request", cacheControl=words, tail=words))
        row = dated("api-request", cacheControl=words, tail=words + ["x"])
        report = self.invoke(ASK, row, reason="unsupported_record", flags=["--name-api-fields"])
        self.assertEqual(report["api_fields"], [dict(key="tail", kind="shape_rule", shape="size")])
        # The budget is per record: two full records pass.
        full = dated("api-request", cacheControl=words, tail=words)
        self.invoke(ASK, full, full, ANSWER)

    def test_walked_field_limits(self):
        producer = load_producer()
        deep = 0
        for _ in range(SHAPE_LEVELS - 1):
            deep = [deep]
        for key, root in {"cacheControl": list, "tail": list, "params": dict, "thread": dict}.items():
            wrap = (lambda v: [v]) if root is list else (lambda v: {"n": v})
            producer.validate_api_request(dated("api-request", **{key: wrap(deep)}))
            for bad, rule in ((wrap([deep]), "depth"), (wrap([0]*4097), "list_length"),
                              (wrap({"bad name": 1}), "key_name"), (wrap(float("inf")), "leaf_type")):
                with self.subTest(key=key, rule=rule):
                    row = dated("api-request", **{key: bad})
                    with self.assertRaisesRegex(producer.Hold, "^unsupported_record$"):
                        producer.validate_api_request(row)
                    self.assertEqual(producer.add_api_fields({}, row)["api_fields"],
                                     [dict(key=key, kind="shape_rule", shape=rule)])

    def test_walked_counts_closed(self):
        producer = load_producer()

        def report(typ, *fields, site="validate_api_request:527", held="unsupported_record"):
            return dict(held=held, at=site, record_type=typ,
                        api_fields=[dict(zip(("key", "kind", "shape"), f)) for f in fields])
        covered = dict(site="covered:1", held="uncovered_text")
        good = [report("api-request", ("tail", "shape_rule", "not_list"), ("keep", "not_int", "bool")),
                report("api-request", ("tail", "shape_leaf", "char:space"), **covered),
                report("api-request-shape", ("shape", "shape_leaf", "char:space"),
                       ("tail", "shape_leaf", "char:space"), **covered)]
        for row in good:
            self.assertEqual(len(list(producer.api_field_counts(row))), len(row["api_fields"]))
        for bad in (report("api-request", ("params", "shape_rule", "not_list")),
                    report("api-request", ("tail", "shape_rule", "not_object")),
                    report("api-request", ("id", "shape_rule", "size")),
                    report("api-request", ("shape", "shape_rule", "size")),
                    report("api-request-shape", ("tail", "shape_rule", "size")),
                    report("api-request", ("keep", "not_int", "int")),
                    report("api-request", ("keep", "not_bool", "int")),
                    report("api-request", ("id", "not_int", "bool")),
                    report("api-request", ("shape", "shape_leaf", "char:space"), **covered),
                    report("api-request-shape", ("tail", "shape_leaf", "char:space"), **covered),
                    report("api-request", ("id", "shape_leaf", "char:space"), **covered)):
            with self.subTest(bad=bad), self.assertRaises(producer.Hold):
                list(producer.api_field_counts(bad))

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
        report = load_producer().privacy_gate.clean_reports(1)["hotvals"]
        script.write_text(f"""import sys, json
obj = {report!r}
if sys.argv[2].endswith('HASHES.json'):
    obj['hot_values'] = 1
print(json.dumps(obj))
""")
        self.versions["hotvals"] = digest(script)
        self.invoke(ASK, reason="hotvals")

    def test_non_string_unit_pin_is_a_scope_hold(self):
        for unit in (None, 7):
            with self.subTest(unit=unit):
                self.invoke(ASK, ANSWER, pin_unit=unit, reason="scope")

    def test_non_string_folder_pin_is_a_scope_hold(self):
        for cwd in (None, 7):
            with self.subTest(cwd=cwd):
                self.invoke(ASK, ANSWER, pin_cwd=cwd, reason="scope")

    def test_other_cwd(self):
        self.invoke(ASK, dict(ANSWER, cwd="/elsewhere"), reason="other_cwd")

    def test_folder_moves_private(self):
        missing = dict(ANSWER)
        del missing["cwd"]
        events = self.invoke(ASK, dict(ANSWER, cwd="/elsewhere"), missing, ASK, folders="any")
        self.assertEqual([e["native_line"] for e in events], [1, 2, 3, 4])
        checks = json.loads((self.output / "checks.json").read_bytes())
        self.assertEqual(checks["folder_rows"], {"/sample": 2, "/elsewhere": 1})
        self.assertEqual(checks["moves"], [
            {"line": 2, "from": "/sample", "to": "/elsewhere"},
            {"line": 4, "from": "/elsewhere", "to": "/sample"},
        ])
        for path in self.output.rglob("*"):
            if path.is_file() and path.name != "checks.json":
                self.assertNotIn(b"/elsewhere", path.read_bytes(), path)
        self.assertNotIn(b"/elsewhere", self.stdout)
        self.assertNotIn("moves", self.report)
        self.assertNotIn("folder_rows", self.report)

    def test_folder_pin_absent(self):
        self.invoke(ASK, dict(ANSWER, cwd="/elsewhere"), folders="any",
                    pin_cwd="/never-visited", reason="other_cwd")
        for path in (b"/never-visited", b"/sample", b"/elsewhere"):
            self.assertNotIn(path, self.stdout)

    def test_folder_pin_once(self):
        events = self.invoke(ASK, dict(ANSWER, cwd="/elsewhere"), folders="any", pin_cwd="/elsewhere")
        self.assertEqual([e["text"] for e in events], ["garden", "rain"])

    def test_no_observed_folders(self):
        # Select by tool so the census needs no working directory.
        call = dict(type="tool_use", id="a", name="lookup", input={})
        rows = [message("assistant", [call]), message("user", [dict(type="tool_result", tool_use_id="a",
                                                                   content="sun")])]
        for row in rows:
            del row["cwd"]
        baseline = self.invoke(*rows, tools={"lookup": "build"})
        self.output = self.output.with_name("opt-in")
        self.assertEqual(self.invoke(*rows, tools={"lookup": "build"}, folders="any"), baseline)
        checks = json.loads((self.output / "checks.json").read_bytes())
        self.assertEqual(checks["moves"], [])
        self.assertEqual(checks["folder_rows"], {})

    def test_folder_holds(self):
        self.invoke(ASK, dict(ANSWER, cwd="/elsewhere"), folders=True, reason="scope")
        self.invoke(ASK, dict(ANSWER, cwd="relative"), folders="any", reason="uncertainty")
        for cwd in (None, False, "", "/bad\nname", "/bad\x7f", "/bad\x85"):
            with self.subTest(cwd=cwd):
                self.invoke(ASK, dict(ANSWER, cwd=cwd), folders="any", reason="other_cwd")
                self.assertNotIn(b"/bad", self.stdout)
        for fields, reason in ((dict(session_id="other"), "identity"),
                               (dict(message=dict(content=[dict(type="image")])), "media")):
            with self.subTest(reason=reason):
                self.invoke(ASK, dict(ANSWER, cwd="/elsewhere", **fields), folders="any", reason=reason)
                self.assertNotIn(b"/elsewhere", self.stdout)

    def fresh(self):
        self.runs = getattr(self, "runs", 0) + 1
        self.output = self.output.with_name(f"candidate-{self.runs}")

    def folders_of(self, *cwds, pin_cwd="/sample"):
        """Admit ASK in /sample, then one row per folder. Return the private folder record."""
        self.fresh()
        self.invoke(ASK, *(dict(ANSWER, cwd=cwd) for cwd in cwds), folders="any", pin_cwd=pin_cwd)
        checks = json.loads((self.output / "checks.json").read_bytes())
        return checks["moves"], checks["folder_rows"]

    @staticmethod
    def clear_flags(unit):
        unit.update(uncertainty=[])
        unit["copies"][0].update(uncertainty=[])

    def test_folder_spelling_rows(self):
        self.assertEqual(self.folders_of(*SPELLINGS), ([], {"/sample": 1 + len(SPELLINGS)}))

    def test_folder_spelling_rows_strict(self):
        self.invoke(ASK, *(dict(ANSWER, cwd=cwd) for cwd in SPELLINGS))
        checks = json.loads((self.output / "checks.json").read_bytes())
        self.assertFalse(checks.keys() & {"moves", "folder_rows"})

    def test_folder_spelling_pin(self):
        for cwd in SPELLINGS:
            with self.subTest(cwd=cwd):
                self.assertEqual(self.folders_of("/sample", pin_cwd=cwd), ([], {"/sample": 2}))

    def test_folder_spelling_pin_strict(self):
        for cwd in SPELLINGS:
            with self.subTest(cwd=cwd):
                self.fresh()
                self.invoke(ASK, ANSWER, pin_cwd=cwd)

    def test_folder_real_moves(self):
        real, link = self.root / "real", self.root / "link"
        real.mkdir()
        link.symlink_to(real, target_is_directory=True)
        # Different folders by text: same prefix, case, Unicode form, link, names made of dots, root.
        path = ["/sample", "/a/b", "/a/bc", "/a/b", "/a/B", "/a/caf\u00e9", "/a/cafe\u0301",
                str(real), str(link), "/a/b", "/a/.b", "/a/b", "/a/b/...", "/"]
        # Each stop is reported in two spellings, so it is one move and two rows.
        moves, rows = self.folders_of(*(cwd for stop in path[1:] for cwd in (stop, "/" + stop + "/.")))
        self.assertEqual(moves, [{"line": 2 * i, "from": path[i - 1], "to": path[i]} for i in range(1, len(path))])
        self.assertEqual(rows, {cwd: 1 if cwd == "/sample" else 2 * path.count(cwd) for cwd in path})

    def test_folder_real_moves_strict(self):
        for cwd in ("/sampler", "/sample/b", "/Sample", "/"):
            with self.subTest(cwd=cwd):
                self.invoke(ASK, dict(ANSWER, cwd=cwd), reason="other_cwd")

    def test_folder_refusals_see_original(self):
        # The census flags these rows first. Clear its flags to reach the producer's own refusal.
        for cwd in (*DOTDOT, "sample", "./sample", "/sample/\n", "/sample/\x85/.", 7):
            with self.subTest(cwd=cwd):
                self.invoke(ASK, dict(ANSWER, cwd=cwd), mutate=self.clear_flags, folders="any", reason="other_cwd")
        for cwd in (DOTDOT[0], DOTDOT[2], "sample", None):
            with self.subTest(cwd=cwd, strict=True):
                self.invoke(ASK, dict(ANSWER, cwd=cwd), mutate=self.clear_flags, reason="other_cwd")

    def test_folder_pin_refusals(self):
        for cwd in (*DOTDOT, "sample", "/sample/\n"):
            with self.subTest(cwd=cwd):
                self.invoke(ASK, ANSWER, pin_cwd=cwd, folders="any", reason="scope")
        # A strict pin is refused even when every row repeats its exact text.
        for cwd in ("/sample/\n", "/sample/\x85/."):
            with self.subTest(cwd=cwd, strict=True):
                self.fresh()
                self.invoke(dict(ASK, cwd=cwd), dict(ANSWER, cwd=cwd), pin_cwd=cwd, reason="scope")
        self.fresh()
        self.invoke(ASK, ANSWER, pin_cwd=DOTDOT[0], reason="scope")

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
    from test_privacy_gate import run_parallel
    run_parallel(ClaudeProducer) if sys.argv[1:] == ["-v"] else unittest.main()
