"""Synthetic native rows and a separately specified reader oracle."""
import gzip
import hashlib
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import privacy_gate
import condense
import view_check
import view_owner
import view_pack
sys.path.pop(0)


def item(kind, **fields):
    return dict(type="response_item", payload=dict(type=kind, **fields))


LONG = "λ" * 2200 + "x\r\n"
META = dict(type="session_meta", payload=dict(id="private-native-id"))


def context(turn):
    return dict(type="turn_context", payload=dict(turn_id=turn))


NATIVE = [
    META, context("first"),
    dict(type="event_msg", payload=dict(type="user_message", message="Again")),
    item("message", role="user", content="Again"),
    context("second"), item("message", role="user", content="Again"),
    context("third"),
    item("message", role="user", content=[dict(type="input_text", text="See"),
                                         dict(type="input_text", text="excerpt", pasted=True)]),
    item("function_call", call_id="a", name="probe", arguments="{}"),
    item("custom_tool_call", call_id="b", name="edit", input="patch"),
    item("custom_tool_call_output", call_id="b", output=LONG),
    item("function_call_output", call_id="a", output="ok"),
    item("message", role="assistant", content="Complete"),
]

# Native line, kind, full body, link. Never derive these
# from the producer, the packed manifest or the input's current length.
FROZEN = [
    (3, "ask", "Again", None),
    (4, "echo", "Again", "e1"),
    (6, "ask", "Again", None),
    (8, "ask", "See", None),
    (8, "ask", "excerpt", None),
    (9, "call", "{}", "c1"),
    (10, "call", "patch", "c2"),
    (11, "result", LONG, "c2"),
    (12, "result", "ok", "c1"),
    (13, "outcome", "Complete", None),
]


class ViewSource(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.session = self.root / "selected.json"
        self.output = self.root / "source.json"
        self.view = self.root / "view"
        (self.root / "index.json").write_text(json.dumps({"global": ["b" * 64], "scoped": {}}))
        # Real gate, synthetic count tools. Reject a harmless sentinel even
        # when only visible after adjacent event bodies are joined.
        for name, report in privacy_gate.clean_reports(2).items():
            if isinstance(report, dict):
                report = repr(report) if name == "residual-count" else json.dumps(report)
            (self.root / (name + ".py")).write_text(
                "from pathlib import Path\nimport sys\n"
                "if any(b'hold-for-review' in Path(arg).read_bytes() for arg in sys.argv[-2:]):\n"
                "    sys.exit(1)\n"
                f"print({report!r})\n")

    def inventory(self, records, provider="codex", archive=False):
        data = b"".join(view_pack.encode(record) + b"\n" for record in records)
        path = self.root / ("native.jsonl.gz" if archive else "native.jsonl")
        path.write_bytes(gzip.compress(data) if archive else data)
        copy = dict(src=str(path), size=path.stat().st_size, mtime=path.stat().st_mtime,
                    source_id="selected")
        session = dict(provider=provider, copies=[copy], uncertainty=[],
                       unit_id=condense.native_key(provider, "private-native-id"))
        if archive:
            session = dict(src=str(path), source_id="selected", source=provider, copies=[copy],
                           label=session["unit_id"], size=len(data),
                           decoded_sha256=hashlib.sha256(data).hexdigest())
        self.session.write_bytes(view_pack.encode(session))
        return path

    def invoke(self, reason=None):
        result = subprocess.run([sys.executable, SCRIPTS / "view_source.py", self.session,
                                 self.output, "--stream", "demo",
                                 "--root", self.root, "--index", "index.json"],
                                capture_output=True, timeout=15, umask=0)
        self.assertEqual(result.stderr, b"")
        if reason:
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(result.stdout), dict(disposition="defer", reason=reason))
            self.assertFalse(self.output.exists())
            return
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn(b"private-native-id", result.stdout + self.output.read_bytes())
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
        return view_pack.read(self.output)

    def roundtrip(self):
        source = self.invoke()
        view_pack.pack(source, self.view, 8000)
        restored = view_pack.verify(source, self.view)
        rows = restored["events"]
        actual = [(r["native_line"], r["kind"], r["text"], r.get("call_id", r.get("echo_of"))) for r in rows]
        self.assertEqual(len(actual), len(FROZEN), "native row count")
        self.assertEqual(actual, FROZEN)
        self.assertEqual(restored["last_complete"], "e10")
        self.assertEqual([r["size_bytes"] for r in rows], [len(r[2].encode()) for r in FROZEN])
        self.assertEqual([r["channel"] for r in rows], ["event_msg"] + ["response_item"] * 9)
        return restored

    def test_deleted_native_tail_breaks_independent_roundtrip(self):
        # Re-inventory the shortened input. Even a successful self-check of
        # that new stream must fail against the independent map.
        self.inventory(NATIVE[:-1])
        with self.assertRaisesRegex(AssertionError, "native row count"):
            self.roundtrip()

    def test_deleted_paste_breaks_independent_roundtrip(self):
        self.inventory(NATIVE[:7] + NATIVE[8:])
        with self.assertRaisesRegex(AssertionError, "native row count"):
            self.roundtrip()

    def test_complete_chain(self):
        self.inventory(NATIVE)
        source = self.roundtrip()
        report = view_owner.classify(source, dict(schema="synthetic-markers-v1", rules=[]))
        rows = report["rows"]
        self.assertEqual([r["origin"] for r in rows[:5]],
                         ["uncertain", "echo", "uncertain", "uncertain", "pasted"])
        self.assertEqual(rows[0]["turn_ref"], rows[1]["turn_ref"])
        self.assertNotEqual(rows[0]["turn_ref"], rows[2]["turn_ref"])
        self.assertEqual(len({r["turn_ref"] for r in rows[3:]}), 1)
        self.assertEqual(rows[3]["delivery"], "mixed")
        identity = dict(stream="demo", revision="d1-v1",
                        source_sha256=hashlib.sha256(self.output.read_bytes()).hexdigest())
        plan, receipts = self.root / "plan", self.root / "receipts"
        plan.write_bytes(view_pack.encode(dict(**identity, overflow=[], segments=[
            dict(reader="one", first=1, last=3), dict(reader="two", first=4, last=10)])))
        with receipts.open("wb") as handle:
            for reader, last, first in (("one", 3, 1), ("two", 10, 4)):
                refs = [dict(row=i, id=f"e{i}", size_bytes=len(body.encode()), primary=i >= first)
                        for i, (_, _, body, _) in enumerate(FROZEN[:last], 1)]
                handle.write(view_pack.encode(dict(**identity, reader=reader, events=refs, findings=[])) + b"\n")
        accepted = view_check.validate(self.output, self.view, plan, receipts)
        self.assertEqual((accepted["disposition"], accepted["primary"], accepted["overlap"]),
                         ("accept", 10, 3))

    def test_structured_refusal_stops_even_after_good_rows(self):
        self.inventory(NATIVE + [item("message", role="assistant", content=[
            dict(type="refusal", refusal="private-native-id")])])
        self.invoke("refused_span")

    def test_refused_content_is_checked_before_role_filtering(self):
        for block, reason in [(dict(type="refusal"), "refused_span"),
                              (dict(type="text", redacted=True), "redaction_required")]:
            with self.subTest(reason=reason):
                self.output = self.root / f"{reason}.json"
                self.inventory(NATIVE + [item("message", role="developer", content=[block])])
                self.invoke(reason)

    def test_adjacent_redaction_stops_before_publication(self):
        self.inventory([META, context("one"), item("message", role="user", content="hold-for-"),
                        item("message", role="assistant", content="review")])
        self.invoke("redaction_required")

    def test_stale_inventory_denies_shortened_source(self):
        path = self.inventory(NATIVE)
        path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[:-1]))
        self.invoke("invalid_source")

    def test_missing_or_ambiguous_selected_copy(self):
        self.inventory(NATIVE, archive=True)
        session = view_pack.read(self.session)
        for copies in ([], session["copies"] * 2, [dict(session["copies"][0], source_id="other")]):
            with self.subTest(count=len(copies)):
                self.session.write_bytes(view_pack.encode(dict(session, copies=copies)))
                self.invoke("invalid_source")

    def test_corrupt_archive_digest_rejects_after_last_line(self):
        self.inventory(NATIVE, archive=True)
        session = view_pack.read(self.session)
        session["decoded_sha256"] = "0" * 64
        self.session.write_bytes(view_pack.encode(session))
        self.invoke("invalid_source")

    def test_gate_is_mandatory(self):
        self.inventory(NATIVE)
        (self.root / "index.json").unlink()
        self.invoke("redaction_required")

    def test_unprojectable_or_incomplete_tail_is_not_silently_lost(self):
        for block, reason in [
            (dict(type="redacted_thinking"), "redaction_required"),
            (dict(type="text", text="private-native-id", truncated=True), "incomplete_span"),
            (dict(type="future", data="private-native-id"), "incomplete_span"),
        ]:
            with self.subTest(kind=block["type"]):
                self.inventory([dict(type="user", message=dict(content="Check")),
                                dict(type="assistant", message=dict(content=[block]))], "claude")
                self.invoke(reason)

    def test_unlinked_result_is_not_an_outcome(self):
        self.inventory([META, context("one"), NATIVE[-2]])
        self.invoke("invalid_link")

    def test_inventory_identity_and_turn_evidence(self):
        for records, reason in (
            ([dict(type="session_meta", payload=dict(id="other")), *NATIVE[1:]], "identity"),
            ([META, NATIVE[2]], "unknown_turn"),
            ([*NATIVE, context("first"), NATIVE[2]], "noncontiguous_turn"),
            ([*NATIVE, item("function_call", name="read", call_id="open", arguments="{}")], "open_call"),
            ([*NATIVE, dict(type="compacted")], "incomplete_span"),
            ([*NATIVE, item("message", role="user", content=[dict(type="input_image")])], "media"),
        ):
            with self.subTest(reason=reason):
                self.inventory(records)
                self.invoke(reason)

    def test_unmarked_paste_remains_mixed_and_complete(self):
        self.inventory([META, context("one"), item("message", role="user", content=[
            dict(type="input_text", text="request"), dict(type="input_text", text="excerpt")])])
        row, = self.invoke()["events"]
        self.assertEqual((row["text"], row["provenance"]),
                         ("request\nexcerpt", dict(actor="unknown", delivery="mixed")))

    def test_echo_requires_opposite_channels_and_same_turn(self):
        self.inventory([META, context("left"), NATIVE[2], NATIVE[2],
                        context("right"), NATIVE[2], context("final"), NATIVE[3]])
        rows = self.invoke()["events"]
        self.assertEqual([r["kind"] for r in rows], ["ask"] * 4)
        self.assertEqual([r["turn_id"] for r in rows], ["t1", "t1", "t2", "t3"])

    def test_structured_tool_text_does_not_replace_sibling_fields(self):
        data = {"text": "full", "other": 42}
        self.inventory([dict(type="tool_use", name="read", id="test", input=data),
                        dict(type="tool_result", tool_use_id="test", content=[data])], "claude")
        call, result = self.invoke()["events"]
        self.assertEqual(json.loads(call["text"]), data)
        self.assertEqual(json.loads(result["text"]), [data])

    def test_claude_archive_keeps_blocks_and_repeats(self):
        ask = dict(type="user", message=dict(content="Again"))
        self.inventory([ask, ask, dict(type="assistant", message=dict(content=[
            dict(type="text", text="refusal is a word"),
            dict(type="tool_use", id="probe", name="read", input={"x": 1})])),
            dict(type="user", message=dict(content=[
                dict(type="tool_result", tool_use_id="probe", content="ok")]))], "claude", True)
        rows = self.invoke()["events"]
        self.assertEqual([r["kind"] for r in rows], ["ask", "ask", "outcome", "call", "result"])
        self.assertEqual([r["native_line"] for r in rows], [1, 2, 3, 3, 4])
        self.assertEqual([r["call_id"] for r in rows[-2:]], ["c1", "c1"])
