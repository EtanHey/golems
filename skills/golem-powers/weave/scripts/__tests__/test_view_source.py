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
ASK = dict(type="user", sessionId="private-native-id", message=dict(content="Check"))
ANSWER = dict(type="assistant", message=dict(content="Done"))


def context(turn):
    return dict(type="turn_context", payload=dict(turn_id=turn))


def completed(kind, **fields):
    return dict(type="event_msg", payload=dict(type="item_completed", item=dict(type=kind, **fields)))


def command(ident, text):
    return completed("CommandExecution", id=ident, command=text, aggregated_output=LONG, exit_code=7)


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


class SourceFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.scratch = self.root / "private"
        self.scratch.mkdir(mode=0o700)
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
                                 "--scratch-dir", self.scratch,
                                 "--root", self.root, "--index", "index.json"],
                                capture_output=True, timeout=15, umask=0)
        self.assertEqual(result.stderr, b"")
        if reason:
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertEqual(json.loads(result.stdout), dict(disposition="defer", reason=reason))
            self.assertFalse(self.output.exists())
            return
        self.assertEqual(result.returncode, 0, result.stdout)
        self.receipt = json.loads(result.stdout)
        self.assertNotIn(b"private-native-id", result.stdout + self.output.read_bytes())
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
        return view_pack.read(self.output)


class ViewSource(SourceFixture):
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
        self.invoke("gate_unavailable")

    def test_missing_gate_tool(self):
        self.inventory(NATIVE)
        (self.root / "shapes.py").unlink()
        self.invoke("gate_unavailable")

    def test_scratch_must_exist_and_be_private(self):
        self.inventory(NATIVE)
        self.scratch.chmod(0o755)
        self.invoke("invalid_scratch")
        self.scratch = self.root / "absent"
        self.invoke("invalid_scratch")
        self.assertFalse(self.scratch.exists())

    def test_scanner_sees_only_private_scratch_and_cleanup(self):
        self.inventory(NATIVE)
        tool = self.root / "shapes.py"
        tool.write_text(tool.read_text() +
                        "for path in map(Path, sys.argv[-2:]):\n"
                        f"    assert path.parent.parent == Path({str(self.scratch)!r})\n"
                        "    assert path.stat().st_mode & 0o777 == 0o600\n")
        self.invoke()
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_web_search_call_keeps_query_and_distinct_links(self):
        web = item("web_search_call", status="completed", action=dict(type="search", query="find λ"))
        self.inventory(NATIVE[:8] + [web, web] + NATIVE[8:])
        source = self.invoke()
        view_pack.expected(source)
        self.assertEqual([(r["kind"], r["text"], r["tool"], r["call_id"])
                          for r in source["events"][5:7]],
                         [("call", "find λ", "web_search", "c1"), ("call", "find λ", "web_search", "c2")])
        self.assertEqual([r["call_id"] for r in source["events"][7:-1]], ["c3", "c4", "c4", "c3"])

    def test_reasoning_counts_summaries_and_empty(self):
        summary = [dict(type="summary_text", text=t) for t in ("first", "second")]
        self.inventory(NATIVE[:-1] + [item("reasoning", summary=[]),
                                      item("reasoning", summary=summary), NATIVE[-1]])
        rows = self.invoke()["events"]
        self.assertEqual((len(rows), rows[-1]["native_line"], rows[-1]["text"]), (10, 15, "Complete"))
        self.assertEqual(self.receipt.get("excluded_reasoning"), 2)
        self.assertEqual(self.receipt.get("excluded_reasoning_text"), 1)

    def test_attachment_prompt_is_mixed(self):
        attachment = dict(type="attachment", attachment=dict(type="queued_command", prompt="Queued"))
        self.inventory([ASK, attachment, ANSWER], "claude")
        rows = self.invoke()["events"]
        self.assertEqual([(r["kind"], r["text"]) for r in rows],
                         [("ask", "Check"), ("ask", "Queued"), ("outcome", "Done")])
        self.assertEqual(rows[1]["provenance"]["delivery"], "mixed")

    def test_unknown_record_midstream(self):
        records = [item("future_kind", text="lost"), dict(type="future"),
                   dict(type="event_msg", payload=dict(type="future")),
                   item("web_search_call", action={})]
        for i, record in enumerate(records):
            with self.subTest(record=record):
                self.output = self.root / f"unknown{i}.json"
                self.inventory(NATIVE[:-1] + [record, NATIVE[-1]])
                self.invoke("unprojected_record")

    def test_unknown_final_record_cannot_certify_earlier_row(self):
        self.inventory(NATIVE + [item("future_kind", text="lost")])
        self.invoke("unprojected_record")

    def test_claude_zero_row_allowlist_excludes_unknown(self):
        metadata = [dict(type="summary"), dict(type="file-history-snapshot"),
                    dict(type="system", level="info")]
        self.inventory([ASK, *metadata, ANSWER], "claude")
        self.assertEqual([r["native_line"] for r in self.invoke()["events"]], [1, 5])
        self.assertEqual(self.receipt["zero_rows"], {"summary": 1, "file-history-snapshot": 1, "system": 1})
        self.output = self.root / "unknown.json"
        self.inventory([ASK, *metadata, dict(type="future"), ANSWER], "claude")
        self.invoke("unprojected_record")

    def test_codex_reasoning_excludes_both_channels(self):
        mirror = dict(type="event_msg", payload=dict(type="agent_reasoning", text="summary"))
        self.inventory([META, context("first"), mirror, item("reasoning", summary="summary"), NATIVE[-1]])
        self.assertEqual([r["native_line"] for r in self.invoke()["events"]], [5])
        self.assertEqual(self.receipt.get("excluded_reasoning"), 2)

    def test_ordered_command_mirrors_and_repeats(self):
        self.inventory([META, context("a"),
                        item("function_call", name="exec", call_id="x", arguments='{"cmd":"one"}'),
                        item("function_call", name="exec_command", call_id="y", arguments={"command": "two"}),
                        item("function_call_output", call_id="y", output="second"),
                        item("function_call_output", call_id="x", output="first"),
                        command("x", "two"), command("y", "one"), command("z", "two"),
                        command("again", "two"), context("b"), command("other", ["shell", "one"])])
        source = self.invoke()
        view_pack.pack(source, self.view, 512)
        rows = view_pack.verify(source, self.view)["events"]
        self.assertEqual([(r["native_line"], r["call_id"]) for r in rows[4:]],
                         [(9, "c3"), (9, "c3"), (10, "c4"), (10, "c4"), (12, "c5"), (12, "c5")])
        self.assertEqual(json.loads(rows[-2]["text"]), ["shell", "one"])
        for row in rows[5::2]:
            self.assertEqual((row["tool"], row["kind"]), ("command_execution", "result"))
            self.assertEqual(json.loads(row["text"]), dict(aggregated_output=LONG, exit_code=7))
        self.assertEqual(self.receipt["zero_rows"]["CommandExecution"], 2)

    def test_file_change_mirror_and_full_result(self):
        changes = {"sample": {"patch": "line"}}
        result = dict(stdout=LONG, stderr="warning", status="completed")
        self.inventory([META, context("a"),
                        item("custom_tool_call", name="apply_patch", call_id="item:f", input='{"patch":["line"]}'),
                        item("custom_tool_call_output", call_id="item:f", output="ok"),
                        completed("FileChange", id="m", changes=["line"], **result),
                        completed("FileChange", id="f", changes=changes, **result)])
        rows = self.invoke()["events"]
        self.assertEqual([(r["kind"], r["tool"], r["call_id"]) for r in rows[2:]],
                         [("call", "file_change", "c2"), ("result", "file_change", "c2")])
        self.assertEqual(json.loads(rows[2]["text"]), changes)
        self.assertEqual(json.loads(rows[3]["text"]), result)
        self.assertEqual(self.receipt["zero_rows"]["FileChange"], 1)

    def test_action_matches_only_same_turn_exact_command(self):
        self.inventory([META, context("one"),
                        item("function_call", name="exec", call_id="s", arguments='{"cmd":"one"}'),
                        item("function_call_output", call_id="s", output="ok"),
                        command("s", "one "),
                        context("two"), command("t", "one")])
        rows = self.invoke()["events"]
        self.assertEqual([r["text"] for r in rows[2:5:2]], ["one ", "one"])
        self.assertEqual(rows[-1]["call_id"], "c3")

    def test_incomplete_actions_never_disappear(self):
        for kind in ("CommandExecution", "FileChange"):
            for fields in (dict(output="ok"), dict(command="x")):
                with self.subTest(kind=kind, fields=fields):
                    self.output = self.root / (kind + next(iter(fields)))
                    self.inventory(NATIVE + [completed(kind, id="a", **fields)])
                    self.invoke("unprojected_record")

    def test_duplicate_action_identity(self):
        self.inventory(NATIVE + [command("dup", "one"), command("dup", "two")])
        self.invoke("invalid_link")

    def test_argv_is_not_a_literal_json_command(self):
        self.inventory([META, context("a"),
                        item("function_call", name="exec", call_id="s", arguments={"cmd": ["one"]}),
                        item("function_call_output", call_id="s", output="ok"),
                        command("one", '["one"]'), command("two", ["one"])])
        rows = self.invoke()["events"]
        self.assertEqual([r["native_line"] for r in rows], [3, 4, 5, 5])
        self.assertEqual(self.receipt["zero_rows"]["CommandExecution"], 1)

    def test_completed_action_keeps_aggregate_and_exit_code(self):
        fields = dict(output="short", aggregated_output=LONG, exit_code=1)
        self.inventory(NATIVE + [completed("CommandExecution", id="x", command="one", **fields)])
        result = self.invoke()["events"][-1]
        self.assertEqual(result["kind"], "result")
        self.assertEqual(json.loads(result["text"]), dict(aggregated_output=LONG, exit_code=1))

    def test_completed_messages_match_role_and_turn_once(self):
        user = completed("UserMessage", content=[dict(type="Text", text="Again")])
        agent = completed("AgentMessage", text="Complete")
        self.inventory([META, context("a"), NATIVE[3], NATIVE[-1], user, agent])
        self.assertEqual([r["text"] for r in self.invoke()["events"]], ["Again", "Complete"])
        self.assertEqual(self.receipt.get("zero_rows"), {"session_meta": 1, "turn_context": 1,
                                                         "UserMessage": 1, "AgentMessage": 1})

    def test_unmatched_message_mirrors_stop(self):
        for i, suffix in enumerate([
                [completed("UserMessage", text="Again ")],
                [completed("AgentMessage", text="Again")],
                [context("b"), completed("UserMessage", text="Again")],
                [completed("AgentMessage", text="Complete")] * 2]):
            with self.subTest(i=i):
                self.output = self.root / f"mismatch{i}"
                self.inventory([META, context("a"), NATIVE[3], NATIVE[-1], *suffix])
                self.invoke("unmatched_mirror")

    def test_completed_reasoning_excludes_summary_and_empty(self):
        self.inventory(NATIVE[:-1] + [completed("Reasoning", summary=[]),
                        completed("Reasoning", summary=[dict(type="summary_text", text="summary")]),
                        NATIVE[-1]])
        rows = self.invoke()["events"]
        self.assertEqual((len(rows), rows[-1]["text"]), (10, "Complete"))
        self.assertEqual(self.receipt["zero_rows"]["Reasoning"], 2)
        self.assertEqual(self.receipt["excluded_reasoning"], 2)

    def test_completed_spans_are_checked_before_matching(self):
        self.inventory(NATIVE + [completed("AgentMessage", content=[
            dict(type="Text", text="Complete", redacted=True)])])
        self.invoke("redaction_required")

    def test_future_completion_stops(self):
        self.inventory(NATIVE + [completed("FutureAction", text="missing")])
        self.invoke("unprojected_record")

    def test_count_harness_and_lifecycle_records(self):
        kinds = ["thread_settings_applied", "token_usage_record", "additional_tools", "world_state"]
        extra = [dict(type="event_msg", payload=dict(type=k)) for k in kinds[:2]]
        self.inventory(NATIVE + extra + [item(k) for k in kinds[2:]] + [item("world_state")])
        self.assertEqual(self.invoke()["last_complete"], "e10")
        self.assertEqual(self.receipt.get("zero_rows"), dict(
            dict.fromkeys(kinds, 1), world_state=2, session_meta=1, turn_context=3))

    def test_claude_no_sessionId_wrong_unit(self):
        self.inventory([dict(type="user", message=dict(content="Check")), ANSWER], "claude")
        unit = view_pack.read(self.session)
        unit["unit_id"] = condense.native_key("claude", "some-other-unit")
        self.session.write_bytes(view_pack.encode(unit))
        self.invoke("identity")

    def test_claude_every_present_session_id_must_match(self):
        for sid in ("", None, "other"):
            with self.subTest(sid=sid):
                self.output = self.root / f"identity{sid}.json"
                self.inventory([ASK, dict(ANSWER, sessionId=sid)], "claude")
                self.invoke("identity")

    def test_claude_compaction_defers(self):
        for marker in (dict(type="system", subtype="compact_boundary"),
                       dict(ASK, isCompactSummary=True)):
            with self.subTest(kind=marker["type"]):
                self.output = self.root / (marker["type"] + ".json")
                self.inventory([ASK, marker, ANSWER], "claude")
                self.invoke("incomplete_span")

    def test_signature_only_thinking_keeps_surrounding_text(self):
        self.inventory([ASK, dict(type="assistant", message=dict(content=[
            dict(type="thinking", thinking="", signature="sig"),
            dict(type="text", text="Done")]))], "claude")
        self.assertEqual([r["text"] for r in self.invoke()["events"]], ["Check", "Done"])

    def test_user_rejected_tool_is_result(self):
        self.inventory([ASK, dict(type="assistant", message=dict(content=[
            dict(type="tool_use", id="t", name="read", input={})])),
            dict(type="user", message=dict(content=[
                dict(type="tool_result", tool_use_id="t", is_error=True,
                     content=condense.CLAUDE_REJECTION)]))], "claude")
        row = self.invoke()["events"][-1]
        self.assertEqual((row["kind"], row["text"], row["call_id"]),
                         ("result", condense.CLAUDE_REJECTION, "c1"))

    def test_permission_denials_are_results(self):
        for status in ("approval_denied", "permission_denied"):
            with self.subTest(status=status):
                self.output = self.root / f"{status}.json"
                body = json.dumps(dict(status=status))
                self.inventory(NATIVE[:-2] + [item("function_call_output", call_id="a", output=body),
                                               NATIVE[-1]])
                row = self.invoke()["events"][-2]
                self.assertEqual((row["kind"], row["text"], row["call_id"]), ("result", body, "c1"))

    def test_stop_reason_refusal_even_in_reasoning_summary(self):
        self.inventory(NATIVE + [item("reasoning", summary=[
            dict(type="summary_text", text="withheld", stop_reason="refusal")])])
        self.invoke("refused_span")

    def test_unprojectable_or_incomplete_tail_is_not_silently_lost(self):
        for block, reason in [
            (dict(type="redacted_thinking"), "redaction_required"),
            (dict(type="text", text="private-native-id", truncated=True), "incomplete_span"),
            (dict(type="future", data="private-native-id"), "incomplete_span"),
        ]:
            with self.subTest(kind=block["type"]):
                self.inventory([ASK,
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
        self.inventory([dict(type="tool_use", sessionId="private-native-id", name="read", id="test", input=data),
                        dict(type="tool_result", tool_use_id="test", content=[data])], "claude")
        call, result = self.invoke()["events"]
        self.assertEqual(json.loads(call["text"]), data)
        self.assertEqual(json.loads(result["text"]), [data])

    def test_claude_archive_keeps_blocks_and_repeats(self):
        ask = dict(ASK, message=dict(content="Again"))
        self.inventory([ask, ask, dict(type="assistant", message=dict(content=[
            dict(type="text", text="refusal is a word"),
            dict(type="tool_use", id="probe", name="read", input={"x": 1})])),
            dict(type="user", message=dict(content=[
                dict(type="tool_result", tool_use_id="probe", content="ok")]))], "claude", True)
        rows = self.invoke()["events"]
        self.assertEqual([r["kind"] for r in rows], ["ask", "ask", "outcome", "call", "result"])
        self.assertEqual([r["native_line"] for r in rows], [1, 2, 3, 3, 4])
        self.assertEqual([r["call_id"] for r in rows[-2:]], ["c1", "c1"])
