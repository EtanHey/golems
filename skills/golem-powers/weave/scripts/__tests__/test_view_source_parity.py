"""Synthetic R3b comparison cases. No external producer or session data required."""
from test_view_source import META, ASK, ANSWER, SourceFixture, command, completed, context, item


def event(kind, **fields):
    return dict(type="event_msg", payload=dict(type=kind, **fields))


def user(text):
    return item("message", role="user", content=[dict(type="input_text", text=text)])


def expected(*specs):
    """Expand the frozen native-line map into the entire public stream."""
    rows = []
    for i, (line, kind, body, turn, *link) in enumerate(specs, 1):
        role, actor, delivery = {
            "ask": ("user", "unknown", "mixed"), "echo": ("user", "unknown", "mixed"),
            "outcome": ("assistant", "agent", "direct"), "call": ("assistant", "agent", "direct"),
            "result": ("tool", "tool", "direct"),
        }[kind]
        channel = "event_msg" if kind == "echo" or link and link[0] == "command_execution" else "response_item"
        fields = dict(echo_of="e1") if kind == "echo" else dict(zip(("tool", "call_id"), link))
        rows.append(dict(native_line=line, kind=kind, text=body, turn_id=turn, row=i, id=f"e{i}",
                         channel=channel, role=role, size_bytes=len(body.encode()),
                         provenance=dict(actor=actor, delivery=delivery), **fields))
    return dict(stream="demo", revision="d1-v1", first=1, last=len(rows), last_complete=rows[-1]["id"],
                events=rows)


START = [META, context("a")]
Q = user("Q")
A = item("message", role="assistant", content="A")
BASE = [*START, user("Repeat"), event("user_message", message="Repeat"), user("typed\npasted"),
        context("b"), user("Repeat"),
        item("function_call", name="left", call_id="L", arguments="x"),
        item("function_call", name="right", call_id="R", arguments="y"),
        item("function_call_output", call_id="R", output="second"),
        item("function_call_output", call_id="L", output="first"),
        item("message", role="assistant", content="end")]
PREFIX = [(3, "ask", "Repeat", "t1"), (4, "echo", "Repeat", "t1"),
          (5, "ask", "typed\npasted", "t1"), (7, "ask", "Repeat", "t2"),
          (8, "call", "x", "t2", "left", "c1"), (9, "call", "y", "t2", "right", "c2"),
          (10, "result", "second", "t2", "right", "c2"), (11, "result", "first", "t2", "left", "c1")]
ROWS = [*PREFIX, (12, "outcome", "end", "t2")]


def parity_cases():
    yield "agent_mirror_before_row", [
        *START, Q, completed("AgentMessage", content=[dict(type="Text", text="A")]), A
    ], expected((3, "ask", "Q", "t1"), (5, "outcome", "A", "t1"))
    yield "user_mirror_before_row", [
        *START, completed("UserMessage", content=[dict(type="Text", text="Q")]), Q, A
    ], expected((4, "ask", "Q", "t1"), (5, "outcome", "A", "t1"))
    yield "lifecycle_task_started_token_count_task_complete", [
        META, event("task_started", turn_id="a"), context("a"), Q, event("token_count", info=None), A,
        event("task_complete", turn_id="a", last_agent_message="A")
    ], expected((4, "ask", "Q", "t1"), (6, "outcome", "A", "t1"))
    yield "developer_message", [
        *START, item("message", role="developer", content=[dict(type="input_text", text="harness")]), Q, A
    ], expected((4, "ask", "Q", "t1"), (5, "outcome", "A", "t1"))
    yield "reasoning_summary", [
        *BASE[:-1], item("reasoning", summary=[dict(type="summary_text", text="T")]), BASE[-1]
    ], expected(*PREFIX, (13, "outcome", "end", "t2"))
    yield "agent_reasoning_raw_content", [
        *BASE, event("agent_reasoning_raw_content", text="raw")
    ], expected(*ROWS)
    # N3 deliberately keeps this self-contained query where R3b stops.
    yield "web_search_call", [
        *BASE, item("web_search_call", status="completed", action=dict(query="q"))
    ], expected(*ROWS, (13, "call", "q", "t2", "web_search", "c3"))
    yield "command_completions_out_of_call_order", [
        *START, item("function_call", name="exec", call_id="x", arguments='{"cmd":"one"}'),
        item("function_call", name="exec", call_id="y", arguments='{"cmd":"two"}'),
        item("function_call_output", call_id="x", output="1"),
        item("function_call_output", call_id="y", output="2"),
        completed("CommandExecution", id="y", command="two", aggregated_output="2", exit_code=0),
        completed("CommandExecution", id="x", command="one", aggregated_output="1", exit_code=0)
    ], expected((3, "call", '{"cmd":"one"}', "t1", "exec", "c1"),
                (4, "call", '{"cmd":"two"}', "t1", "exec", "c2"),
                (5, "result", "1", "t1", "exec", "c1"), (6, "result", "2", "t1", "exec", "c2"))
    yield "command_with_status_field", [
        *START, Q, completed("CommandExecution", id="z", command="ls", aggregated_output="o",
                             exit_code=0, status="completed")
    ], expected((3, "ask", "Q", "t1"), (4, "call", "ls", "t1", "command_execution", "c1"),
                (4, "result", '{"aggregated_output":"o","exit_code":0}', "t1", "command_execution", "c1"))
    yield "settings_cwd_devinstr_roots", [
        *BASE, event("thread_settings_applied", thread_settings=dict(
            cwd="/fixture", developer_instructions="fixture", runtime_workspace_roots=["/fixture"]))
    ], expected(*ROWS)
    yield "settings_bad_root", [
        *BASE, event("thread_settings_applied", runtime_workspace_roots=["not a path"])
    ], "unprojected_record"
    yield "top_level_world_state", [*BASE, dict(type="world_state", payload=dict(type="x"))], "unprojected_record"
    # L belongs to "left", so it cannot verify an exec notification.
    yield "exec_command_end_lifecycle", [*BASE, event("exec_command_end", call_id="L")], "unprojected_record"


class ViewSourceParity(SourceFixture):
    def test_parity_rows(self):
        for name, records, want in parity_cases():
            with self.subTest(case=name):
                self.output = self.root / name
                self.inventory(records)
                if isinstance(want, str):
                    self.invoke(want)
                else:
                    self.assertEqual(self.invoke(), want)
                    self.assertEqual(self.receipt.get("record_balance", {}).get("total"), len(records))
                    if name == "settings_cwd_devinstr_roots":
                        self.assertEqual(self.receipt["excluded_harness"], 3)

    def reject(self, record):
        self.inventory(BASE + [record])
        self.invoke("unprojected_record")

    def test_orphan_exec(self):
        self.reject(event("exec_command_end", call_id="zz", aggregated_output="ORPHANOUT", exit_code=0))

    def test_orphan_mcp(self):
        self.reject(event("mcp_tool_call_end", call_id="zz", result=dict(content=[dict(type="text", text="MCPOUT")])))

    def test_orphan_agent_reasoning_is_counted(self):
        self.inventory(BASE + [event("agent_reasoning", text="REASONTEXT")])
        self.assertEqual(self.invoke(), expected(*ROWS))
        self.assertEqual(self.receipt.get("excluded_reasoning"), 1)

    def test_lifecycle_requires_earlier_response_call(self):
        self.inventory([*START, event("exec_command_begin", call_id="x"),
                        item("function_call", name="exec", call_id="x", arguments="x"),
                        item("function_call_output", call_id="x", output="ok")])
        self.invoke("unprojected_record")

    def test_verified_lifecycle_counts(self):
        records = [*START]
        counts = dict(session_meta=1, turn_context=1)
        for family, tool in [("exec_command", "exec"), ("patch_apply", "apply_patch"),
                             ("mcp_tool_call", "mcp__fixture__read"), ("web_search", "web_search")]:
            records.append(item("function_call", name=tool, call_id=family, arguments="request"))
            for suffix in ("_begin", "_end"):
                records.append(event(family + suffix, call_id=family))
                counts[family + suffix] = 1
            records.append(item("function_call_output", call_id=family, output="ok"))
        self.inventory(records)
        self.assertEqual(len(self.invoke()["events"]), 8)
        self.assertEqual(self.receipt["zero_rows"], counts)

    def test_hosted_search_lifecycle(self):
        self.inventory([*START, item("web_search_call", id="w", action=dict(query="q")),
                        event("web_search_end", call_id="w")])
        self.assertEqual(self.invoke(), expected((3, "call", "q", "t1", "web_search", "c1")))
        self.assertEqual(self.receipt["zero_rows"].get("web_search_end"), 1)

    def test_bad_setting(self):
        self.reject(dict(type="token_usage_record", payload=dict(message="extra")))
        self.inventory([*BASE, dict(type="token_usage_record", payload=dict(model="fixture", tokens=4))])
        self.assertEqual(self.invoke(), expected(*ROWS))

    def test_usage_with_message(self):
        self.reject(event("token_usage_record", message="USAGETEXT"))

    def test_world_state_user_text(self):
        self.reject(item("world_state", role="user", text="WORLDTEXT"))

    def test_tools_with_call_id(self):
        self.reject(item("additional_tools", call_id="unlinked"))

    def test_task_turn_and_harness_counts(self):
        self.inventory([META, event("task_started", turn_id="a"), Q,
                        event("task_started", turn_id="b"), item("message", role="system", content="setup"),
                        item("message", role="developer", content="instructions"),
                        dict(type="world_state", payload={}), dict(type="token_usage_record", payload=dict(tokens=1)),
                        event("thread_settings_applied", thread_settings=dict(cwd="/fixture",
                              developer_instructions="setup", runtime_workspace_roots=["/a", "/b"])), A])
        self.assertEqual(self.invoke(), expected((3, "ask", "Q", "t1"), (10, "outcome", "A", "t2")))
        self.assertEqual(self.receipt["excluded_harness"], 7)
        self.assertEqual(self.receipt["zero_rows"]["task_started"], 2)

    def test_record_balance_counts_records_once(self):
        self.inventory([*START, item("message", role="user", content=[
            dict(type="text", text="a"), dict(type="text", pasted=True, text="b")]),
            command("a", "ls"), completed("Reasoning"), item("reasoning", content="hidden"),
            item("message", role="developer", content="hidden")])
        self.assertEqual(len(self.invoke()["events"]), 4)
        self.assertEqual(self.receipt.get("record_balance"), dict(total=7, emitted=2, zero_rows=2, excluded=3))

    def test_claude_record_balance(self):
        self.inventory([ASK, dict(type="summary", content="label"), dict(type="system", content="notice"),
                        dict(type="assistant", message=dict(content=[
                            dict(type="thinking", thinking="", signature="sig")])), ANSWER], "claude")
        self.invoke()
        self.assertEqual(self.receipt.get("record_balance"), dict(total=5, emitted=2, zero_rows=3, excluded=0))

    def test_command_requires_aggregate_and_integer_exit(self):
        for i, fields in enumerate([dict(output="o", exit_code=1), dict(aggregated_output="o"),
                                    dict(aggregated_output="o", exit_code=True)]):
            with self.subTest(fields=fields):
                self.output = self.root / f"bad-command-{i}"
                self.reject(completed("CommandExecution", id="x", command="one", **fields))

    def test_file_requires_changes_and_result_fields(self):
        fields = dict(changes=["patch"], stdout="", stderr="", status="completed")
        for key in fields:
            with self.subTest(missing=key):
                self.output = self.root / key
                remaining = {k: v for k, v in fields.items() if k != key}
                if key == "changes":
                    remaining["command"] = "patch"
                self.reject(completed("FileChange", id="f", output="o", **remaining))

    def test_patch_changes_alias_does_not_consume_file_change(self):
        self.inventory([*START, item("function_call", name="apply_patch", call_id="p", arguments='{"changes":["x"]}'),
                        item("function_call_output", call_id="p", output="ok"),
                        completed("FileChange", id="f", changes=["x"], stdout="full", stderr="",
                                  status="completed", exit_code=0, output="short")])
        rows = self.invoke()["events"]
        self.assertEqual([r["text"] for r in rows[2:]], [
            '["x"]', '{"exit_code":0,"status":"completed","stderr":"","stdout":"full"}'])
