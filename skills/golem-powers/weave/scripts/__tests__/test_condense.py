#!/usr/bin/env python3
"""Synthetic, real-CLI contracts for both harnesses in both eras."""
import json
import argparse
import contextlib
import gzip
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from unittest.mock import patch
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "condense.py"


def claude(role, content, **extra):
    return dict(type=role, timestamp="2026-10-01T10:00:00Z", sessionId="synthetic-claude",
                message=dict(role=role, content=content), **extra)


def codex(kind, **payload):
    return dict(type=kind, timestamp="2026-11-01T11:00:00Z", payload=payload)


def message(role, body):
    return codex("response_item", type="message", role=role,
                 content=[dict(type="input_text" if role == "user" else "output_text", text=body)])


def usage(i, o, cached=0):
    return codex("event_msg", type="token_count", info=dict(
        total_token_usage=dict(input_tokens=i, output_tokens=o, cached_input_tokens=cached),
        last_token_usage=dict(input_tokens=i, output_tokens=o, cached_input_tokens=cached)))


class CondenseCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.claude = self.base / "claude"
        self.codex = self.base / "codex"
        self.claude.mkdir()
        self.codex.mkdir()
        self.out = self.base / "out"

    def write(self, root, name, rows):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
        return path

    def run_cli(self, mode="all", *flags, expected=0):
        result = subprocess.run([sys.executable, str(SCRIPT), mode, "--mac", "synthetic-mac",
                                 "--output-dir", str(self.out), "--claude-root", str(self.claude),
                                 "--codex-root", str(self.codex), *flags], capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stderr + result.stdout)
        self.assertEqual(result.stderr, "")
        terminal = json.loads(result.stdout)
        self.assertTrue(all(isinstance(value, int) for value in terminal.values()))
        return terminal

    def rows(self, name):
        return [json.loads(line) for line in (self.out / name).read_text().splitlines()]

    def receipt(self):
        result = json.loads((self.out / "done.json").read_text())
        self.assertEqual(result["processed"], result["total"])
        return result

    def test_four_shapes_and_usage_coverage(self):
        cmux = claude("assistant", [dict(type="tool_use", id="c1", name="mcp__cmuxlayer__read_screen", input={})])
        cmux["message"].update(id="a1", usage=dict(input_tokens=10, output_tokens=2,
            cache_read_input_tokens=20, cache_creation_input_tokens=4))
        later = claude("assistant", [dict(type="text", text="Synthetic completion")])
        later["message"].update(id="a1", usage=dict(input_tokens=10, output_tokens=7,
            cache_read_input_tokens=20, cache_creation_input_tokens=4))
        self.write(self.claude, "cmux.jsonl", [claude("user", "Synthetic request", cwd="/synthetic/repo",
            gitBranch="feature", isSidechain=False), cmux, later, later])
        self.write(self.claude, "t3.jsonl", [claude("user", "Synthetic task", entrypoint="t3-code")])
        self.write(self.codex, "cmux.jsonl", [codex("session_meta", id="synthetic-codex-cmux",
            cwd="/synthetic/tree", git=dict(branch="work", repository_url="https://example.invalid/repo")),
            message("user", "Synthetic operator input"),
            codex("response_item", type="function_call", call_id="f1", name="mcp__cmux__list_surfaces", arguments="{}"),
            usage(100, 20, 40), usage(100, 20, 40), usage(170, 30, 50)])
        self.write(self.codex, "t3.jsonl", [codex("session_meta", id="synthetic-codex-t3", originator="T3 Code"),
            message("user", "Another synthetic operator request"), usage(8, 3)])
        counts = self.run_cli()
        self.assertEqual(counts["processed"], 4)
        self.assertTrue(self.receipt()["complete"])
        inventory = self.rows("session-inventory.jsonl")
        groups = {(r["harness"], r["era"]): r for r in inventory}
        self.assertEqual(set(groups), {("claude", "cmux"), ("claude", "t3"), ("codex", "cmux"), ("codex", "t3")})
        self.assertEqual(groups["claude", "cmux"]["tokens"], dict(input=10, output=7, cache_read=20, cache_write=4))
        self.assertEqual(groups["codex", "cmux"]["tokens"], dict(input=170, output=30, cache_read=50, cache_write=None))
        self.assertIsNone(groups["claude", "t3"]["tokens"]["input"])
        self.assertIsNone(groups["claude", "t3"]["repo"])
        self.assertIsNone(groups["claude", "cmux"]["worktree_path"])
        self.assertFalse(groups["claude", "cmux"]["is_subagent"])
        self.assertEqual(groups["codex", "cmux"]["git_branch"], "work")
        census = json.loads((self.out / "census.json").read_text())["groups"]
        self.assertEqual(sum(g["sessions_without_usage"] for g in census), 1)
        self.assertTrue(all(g["content_token_estimate"]["estimate"] for g in census))
        self.assertEqual(sum(g["bytes"] for g in census), sum(r["bytes"] for r in inventory))

    def test_owner_relays_repeats_and_tools_with_raw_offsets(self):
        source = self.write(self.claude, "private.jsonl", [
            claude("user", "You are testing a synthetic behavior"),
            claude("user", "[T3 Code: synthetic forwarded message]"),
            claude("user", "<task-notification>Synthetic child completion</task-notification>"),
            claude("user", "You are testing a synthetic behavior"),
            claude("assistant", [dict(type="tool_use", id="tool1", name="synthetic_exec", input=dict(cmd="synthetic"))]),
            claude("user", [dict(type="tool_result", tool_use_id="tool1", is_error=True,
                                 content="Exit code 7\nSynthetic command failure")],
                   toolUseResult="Error: Exit code 7\nSynthetic command failure"),
            claude("user", "Read and follow the synthetic spec"),
        ])
        self.run_cli("all", "--text-bytes", "12")
        owners = self.rows("owner.jsonl")
        self.assertEqual([r["raw_line"] for r in owners], [1, 7])
        rows = self.rows("sessions.jsonl")
        self.assertEqual([r["raw_line"] for r in rows if r["kind"] == "relay"], [2, 3, 4])
        tools = [r for r in rows if r["kind"].startswith("tool_")]
        self.assertEqual(len(tools), 2)
        self.assertTrue(all(r["tool"] == "synthetic_exec" for r in tools))
        result = tools[1]
        self.assertEqual(result["size_bytes"], len("Exit code 7\nSynthetic command failure"))
        self.assertTrue(result["truncated"])
        self.assertEqual(result["raw_path"], str(source.resolve()))
        errors = self.rows("outcomes.jsonl")
        self.assertEqual({r["outcome"] for r in errors}, {"tool_error", "nonzero_exit"})
        self.assertTrue(all(r["raw_line"] == 6 for r in errors))
        self.assertEqual(self.rows("session-inventory.jsonl")[0]["owner_turns"], len(owners))
        self.assertTrue(all(r["era"] == "t3" for r in rows))  # evidence arrived after row 1

    def test_codex_custom_tools_and_mirrored_owner_event(self):
        self.write(self.codex, "tools.jsonl", [codex("session_meta", id="synthetic-tools", originator="T3 Code"),
            codex("event_msg", type="user_message", message="Synthetic mirror"),
            message("user", "Synthetic mirror"),
            codex("response_item", type="custom_tool_call", call_id="c", name="synthetic_patch", input="synthetic input"),
            codex("response_item", type="custom_tool_call_output", call_id="c", output=dict(exit_code=2, isError=True)),
            codex("event_msg", type="turn_aborted")])
        self.run_cli()
        self.assertEqual(len(self.rows("owner.jsonl")), 1)
        tools = [r for r in self.rows("sessions.jsonl") if r["kind"].startswith("tool_")]
        self.assertEqual([r["tool"] for r in tools], ["synthetic_patch", "synthetic_patch"])
        self.assertIn("cancelled", {r["outcome"] for r in self.rows("outcomes.jsonl")})

    def test_unknown_and_conflicting_era_do_not_guess(self):
        self.write(self.claude, "sdk.jsonl", [claude("user", "Synthetic instructions mention T3 Code and mcp__cmux__list", entrypoint="sdk-ts")])
        self.write(self.codex, "cli.jsonl", [codex("session_meta", id="synthetic-cli", originator="codex-tui")])
        self.write(self.claude, "conflict.jsonl", [claude("user", "Synthetic request", entrypoint="t3-code", cmux_workspace_id="synthetic-workspace")])
        self.run_cli("inventory")
        inventory = self.rows("session-inventory.jsonl")
        self.assertTrue(all(r["era"] == "unknown" for r in inventory))
        self.assertEqual(sum(r["era_evidence"] != ["none"] for r in inventory), 1)
        self.assertFalse((self.out / "sessions.jsonl").exists())

    def test_codex_counter_reset_missing_usage_and_zero(self):
        self.write(self.codex, "reset.jsonl", [codex("session_meta", id="synthetic-reset"), usage(100, 30), usage(10, 4), usage(10, 4)])
        self.write(self.codex, "last-only.jsonl", [codex("event_msg", type="token_count", info=dict(last_token_usage=dict(input_tokens=50)))])
        self.write(self.codex, "zero.jsonl", [usage(0, 0)])
        self.run_cli("inventory-census")
        inventory = {Path(r["path"]).name: r for r in self.rows("session-inventory.jsonl")}
        self.assertEqual(inventory["reset.jsonl"]["tokens"]["input"], 110)
        self.assertEqual(inventory["reset.jsonl"]["cumulative_resets"], 1)
        self.assertIsNone(inventory["last-only.jsonl"]["tokens"]["input"])
        self.assertEqual(inventory["zero.jsonl"]["tokens"]["input"], 0)
        self.assertFalse((self.out / "sessions.jsonl").exists())

    def test_subagent_metadata_and_mixed_blocks(self):
        self.write(self.codex, "child.jsonl", [codex("session_meta", id="synthetic-child",
            source=dict(subagent=dict(thread_spawn=dict(parent_thread_id="synthetic-parent")))), message("user", "Synthetic delegated prompt")])
        self.write(self.claude, "mixed.jsonl", [claude("user", [dict(type="text", text="Synthetic operator question"),
            dict(type="tool_result", tool_use_id="unknown", content="Synthetic result")])])
        self.run_cli()
        inventory = {Path(r["path"]).name: r for r in self.rows("session-inventory.jsonl")}
        self.assertTrue(inventory["child.jsonl"]["is_subagent"])
        self.assertEqual(inventory["child.jsonl"]["parent_session_id"], "synthetic-parent")
        self.assertEqual(inventory["child.jsonl"]["owner_turns"], 0)
        self.assertEqual(len(self.rows("owner.jsonl")), 1)
        self.assertEqual(sum(r["kind"] == "tool_result" for r in self.rows("sessions.jsonl")), 1)

    def test_bad_and_oversized_lines_are_incomplete_with_offsets(self):
        path = self.write(self.codex, "bad.jsonl", [message("user", "Synthetic short message")])
        with path.open("a") as f:
            f.write("not-json\n" + json.dumps(dict(oversized="x" * 1024)) + "\n")
        counts = self.run_cli("all", "--max-record-bytes", "300", expected=1)
        self.assertEqual(counts["parse_errors"], 2)
        self.assertFalse(self.receipt()["complete"])
        errors = self.rows("outcomes.jsonl")
        self.assertEqual([r["raw_line"] for r in errors], [2, 3])
        self.assertEqual([r["outcome"] for r in errors], ["invalid_json", "record_too_large"])

    def test_output_inside_source_is_rejected_before_writes(self):
        self.out = self.claude / "bad-output"
        self.assertEqual(self.run_cli(expected=1), dict(run_errors=1))
        self.assertFalse(self.out.exists())

    def test_unicode_byte_truncation_and_distinct_long_owners(self):
        self.write(self.claude, "unicode.jsonl", [claude("user", "éé-first"), claude("user", "éé-second")])
        self.run_cli("all", "--text-bytes", "3")
        owners = self.rows("owner.jsonl")
        self.assertEqual(len(owners), 2)
        self.assertEqual([r["text"] for r in owners], ["é", "é"])
        self.assertEqual(owners[0]["size_bytes"], len("éé-first".encode()))

    def test_late_subagent_metadata_matches_owner_output(self):
        self.write(self.claude, "late.jsonl", [claude("user", "Synthetic inherited prompt"),
            claude("user", "Synthetic inherited prompt"),
            claude("assistant", [dict(type="text", text="Synthetic child response")], isSidechain=True)])
        self.run_cli()
        self.assertEqual(self.rows("owner.jsonl"), [])
        meta = self.rows("session-inventory.jsonl")[0]
        self.assertEqual(meta["owner_turns"], 0)
        self.assertEqual(meta["filtered_owner_rows"]["subagent_context"], 2)

    def test_large_stream_has_exact_denominator_and_empty_run_completes(self):
        path = self.claude / "stream.jsonl"
        with path.open("w") as handle:
            for i in range(2500):
                handle.write(json.dumps(claude("user", f"Synthetic turn {i}")) + "\n")
        self.run_cli("inventory-census")
        self.assertEqual(self.rows("session-inventory.jsonl")[0]["owner_turns"], 2500)
        # Selecting an empty source is a valid zero-denominator run, not a missing receipt.
        self.claude = self.base / "empty-claude"
        self.run_cli("inventory")
        self.assertEqual(self.receipt()["processed"], 0)
        self.assertTrue(self.receipt()["complete"])

    def test_all_three_modes_work_independently(self):
        self.write(self.codex, "independent.jsonl", [codex("session_meta", id="synthetic-independent"),
            message("user", "Synthetic request"), usage(20, 10)])
        for mode in ("inventory", "census", "condense"):
            self.out = self.base / mode
            self.run_cli(mode)
            self.assertTrue(self.receipt()["complete"])
        self.assertEqual(self.rows("owner.jsonl")[0]["text"], "Synthetic request")

    def test_file_units_keep_native_session_ids_and_parent_era(self):
        parent = claude("assistant", [dict(type="tool_use", id="parent-call",
            name="mcp__cmuxlayer__list_surfaces", input={})])
        self.write(self.claude, "synthetic-claude.jsonl", [parent])
        for name in ("agent-a.jsonl", "agent-b.jsonl", "workflows/synthetic-workflow/agent-c.jsonl"):
            self.write(self.claude, f"synthetic-claude/subagents/{name}",
                       [claude("user", "Synthetic delegated prompt")])
        self.write(self.claude, "missing-id.jsonl", [dict(type="user", message=dict(content="Synthetic no-id input"))])
        self.run_cli()
        inventory = self.rows("session-inventory.jsonl")
        self.assertEqual(len({row.get("unit_id") for row in inventory}), len(inventory))
        children = [row for row in inventory if "/subagents/" in row["path"]]
        self.assertEqual(len(children), 3)
        for row in children:
            self.assertEqual(row["session_id"], "synthetic-claude")
            self.assertEqual(row["parent_session_id"], "synthetic-claude")
            self.assertTrue(row["is_subagent"])
            self.assertEqual(row["era"], "cmux")
            self.assertEqual(row["era_source"], "parent")
            self.assertEqual(row["owner_turns"], 0)
        no_id = next(row for row in inventory if row["path"].endswith("missing-id.jsonl"))
        self.assertIsNone(no_id["session_id"])
        self.assertTrue(all(row.get("unit_id") for row in self.rows("sessions.jsonl")))
        first_ids = {row["path"]: row["unit_id"] for row in inventory}
        self.out = self.base / "repeat-out"
        self.run_cli("inventory")
        self.assertEqual(first_ids, {row["path"]: row["unit_id"] for row in self.rows("session-inventory.jsonl")})

    def test_parent_cannot_overwrite_direct_or_conflicting_era(self):
        self.write(self.claude, "synthetic-claude.jsonl", [claude("user", "Synthetic parent", entrypoint="t3-code")])
        self.write(self.claude, "synthetic-claude/subagents/direct.jsonl", [claude("assistant", [
            dict(type="tool_use", id="direct-call", name="mcp__cmux__list_surfaces", input={})])])
        self.write(self.claude, "synthetic-claude/subagents/conflict.jsonl", [claude("user", "Synthetic conflict",
            entrypoint="t3-code", cmux_workspace_id="synthetic-workspace")])
        self.write(self.claude, "absent-parent/subagents/orphan.jsonl", [claude("assistant", "Synthetic orphan")])
        self.run_cli("inventory")
        by_name = {Path(row["path"]).name: row for row in self.rows("session-inventory.jsonl")}
        self.assertEqual(by_name["direct.jsonl"]["era"], "cmux")
        self.assertEqual(by_name["conflict.jsonl"]["era"], "unknown")
        self.assertEqual(by_name["orphan.jsonl"]["era"], "unknown")
        self.assertEqual(by_name["orphan.jsonl"]["parent_session_id"], "absent-parent")

    def test_hyphenated_t3_calls_and_worktree_cwd(self):
        self.write(self.claude, "hyphen.jsonl", [claude("assistant", [dict(type="tool_use", id="t3-call",
            name="mcp__t3-code__delegate_task", input={})], entrypoint="sdk-ts")])
        t3cwd = str(Path.home() / ".t3/worktrees/repo/branch/subdirectory")
        self.write(self.claude, "cwd.jsonl", [claude("user", "Synthetic worktree", cwd=t3cwd)])
        self.write(self.claude, "ordinary.jsonl", [claude("user", "Synthetic ordinary", cwd="/synthetic/repo")])
        self.run_cli("inventory")
        by_name = {Path(row["path"]).name: row for row in self.rows("session-inventory.jsonl")}
        self.assertEqual(by_name["hyphen.jsonl"]["era"], "t3")
        self.assertEqual(by_name["hyphen.jsonl"]["entrypoint"], "sdk-ts")
        self.assertEqual(by_name["cwd.jsonl"]["era"], "t3")
        self.assertEqual(by_name["cwd.jsonl"]["worktree_path"], str(Path.home() / ".t3/worktrees/repo/branch"))
        self.assertEqual(by_name["ordinary.jsonl"]["era"], "unknown")

    def test_outcomes_ignore_ordinary_cancellation_and_refusal_words(self):
        self.write(self.codex, "ordinary-output.jsonl", [
            codex("response_item", type="function_call_output", call_id="ordinary", output="Synthetic report: cancelled=0; refused=0; refusal scenarios passed"),
            codex("response_item", type="function_call_output", call_id="example", output="Example code: exit_code = 7; permission denied is sample text"),
            codex("response_item", type="function_call_output", call_id="object", output=dict(error="Synthetic example field", exit_code=0))])
        self.run_cli()
        self.assertEqual(self.rows("outcomes.jsonl"), [])
        self.assertEqual(sum(row["kind"] == "tool_result" for row in self.rows("sessions.jsonl")), 3)

    def test_structured_harness_refusals_cancellations_and_tool_exits(self):
        self.write(self.codex, "structured.jsonl", [
            codex("response_item", type="function_call_output", call_id="failed", output=dict(exit_code=9)),
            codex("event_msg", type="task_cancelled"),
            codex("response_item", type="message", role="assistant", content=[dict(type="refusal", refusal="Synthetic model refusal")]),
            codex("response_item", type="message", role="assistant", content=[dict(type="refusal", refusal="Synthetic model refusal")])])
        self.run_cli()
        errors = self.rows("outcomes.jsonl")
        by_line = {n: {row["outcome"] for row in errors if row["raw_line"] == n} for n in range(1, 5)}
        self.assertEqual(by_line[1], {"nonzero_exit"})
        self.assertIn("cancelled", by_line[2])
        self.assertIn("refusal", by_line[3])
        self.assertIn("refusal", by_line[4])

    def test_codex_explicit_non_subagent_source_and_repo_worktree(self):
        self.write(self.codex, "main.jsonl", [codex("session_meta", id="synthetic-main", source="cli", cwd="/synthetic/repo/.worktrees/branch/src")])
        self.run_cli("inventory")
        meta = self.rows("session-inventory.jsonl")[0]
        self.assertFalse(meta["is_subagent"])
        self.assertEqual(meta["worktree_path"], "/synthetic/repo/.worktrees/branch")

    def test_claude_bash_exit_shape(self):
        self.write(self.claude, "bash-exit.jsonl", [claude("user", [dict(type="tool_result",
            tool_use_id="synthetic-bash", is_error=True, content="Exit code 7\nSynthetic command failure")],
            toolUseResult="Error: Exit code 7\nSynthetic command failure")])
        self.run_cli()
        self.assertEqual({r["outcome"] for r in self.rows("outcomes.jsonl")}, {"tool_error", "nonzero_exit"})

    def test_claude_harness_rejection_shape(self):
        rejection = "The user doesn't want to take this action right now. STOP what you are doing and wait for the user to tell you how to proceed."
        self.write(self.claude, "rejection.jsonl", [claude("user", [dict(type="tool_result",
            tool_use_id="synthetic-rejection", is_error=True, content=rejection)], toolUseResult="Error: "+rejection)])
        self.run_cli()
        self.assertIn("refusal", {r["outcome"] for r in self.rows("outcomes.jsonl")})

    def test_claude_interrupt_markers_are_outcomes_not_owner_turns(self):
        markers = ("[Request interrupted by user]", "[Request interrupted by user for tool use]")
        self.write(self.claude, "interrupt.jsonl", [claude("user", marker) for marker in markers])
        self.run_cli()
        self.assertEqual(self.rows("session-inventory.jsonl")[0]["owner_turns"], 0)
        self.assertEqual(self.rows("owner.jsonl"), [])
        self.assertEqual([r["raw_line"] for r in self.rows("outcomes.jsonl") if r["outcome"] == "cancelled"], [1, 2])

    def test_codex_classic_metadata_exit_shape(self):
        self.write(self.codex, "classic.jsonl", [codex("response_item", type="function_call_output",
            call_id="synthetic-classic", output=json.dumps(dict(output="Synthetic failure", metadata=dict(exit_code=3))))])
        self.run_cli()
        self.assertEqual({r["outcome"] for r in self.rows("outcomes.jsonl")}, {"nonzero_exit"})

    def test_codex_unified_exec_exit_line_shape(self):
        self.write(self.codex, "unified.jsonl", [codex("response_item", type="function_call_output",
            call_id="synthetic-unified", output="Chunk ID: synthetic\nWall time: 0.01 seconds\nProcess exited with code -9\nOutput:\nSynthetic failure")])
        self.run_cli()
        self.assertEqual({r["outcome"] for r in self.rows("outcomes.jsonl")}, {"nonzero_exit"})

    def test_sdk_oneshot_cwd_only_is_unknown_with_named_evidence(self):
        cwd = str(Path.home()/".t3/worktrees/synthetic-repo/synthetic-branch")
        for entry in ("sdk-cli", "sdk-ts"):
            self.write(self.claude, entry+".jsonl", [claude("user", "Synthetic one-shot", entrypoint=entry, cwd=cwd)])
        self.run_cli("inventory")
        for row in self.rows("session-inventory.jsonl"):
            self.assertEqual(row["era"], "unknown")
            self.assertEqual(row["era_evidence"], ["t3-worktree-cwd-only"])

    def test_named_evidence_and_sdk_multiturn_control(self):
        cwd = str(Path.home()/".t3/worktrees/synthetic-repo/synthetic-branch")
        self.write(self.claude, "multi.jsonl", [claude("user", "Synthetic first", entrypoint="sdk-ts", cwd=cwd),
            claude("user", "Synthetic second")])
        self.write(self.claude, "tool.jsonl", [claude("assistant", [dict(type="tool_use", id="synthetic",
            name="mcp__t3-code__delegate_task", input={})])])
        self.write(self.claude, "none.jsonl", [claude("user", "Synthetic unknown")])
        self.run_cli("inventory")
        rows={Path(r['path']).name:r for r in self.rows('session-inventory.jsonl')}
        self.assertEqual(rows['multi.jsonl']['era'], 't3')
        self.assertEqual(rows['multi.jsonl']['era_evidence'], ['t3-worktree-cwd'])
        self.assertEqual(rows['tool.jsonl']['era_evidence'], ['t3-tool-call'])
        self.assertEqual(rows['none.jsonl']['era_evidence'], ['none'])

    def test_claude_native_worktree_path(self):
        self.write(self.claude, 'native-tree.jsonl', [claude('user', 'Synthetic native tree',
            cwd='/synthetic/repo/.claude/worktrees/branch/src')])
        self.run_cli('inventory')
        self.assertEqual(self.rows('session-inventory.jsonl')[0]['worktree_path'],
                         '/synthetic/repo/.claude/worktrees/branch')

    def census_with_change(self, change, *, archive=False):
        module = self.module()
        config = self.base / "domain.json"
        config.write_text(json.dumps(dict(schema_version=1, domain="synthetic",
            paths=["/synthetic/repo"], tools={"synthetic_build": "build"}, commands={})))
        args = argparse.Namespace(mode="inventory-census", mac="synthetic-mac", output_dir=self.out,
            claude_root=[self.claude], codex_root=[], max_record_bytes=1024, domain="synthetic",
            domain_config=config, as_of="2026-10-02T00:00:00Z", t3_metadata=None)
        source = self.claude / ("live.jsonl.gz" if archive else "live.jsonl")
        tool = claude("assistant", [dict(type="tool_use", name="synthetic_build", input={})])
        # A row at the cutoff is already in the prefix. The appended row is
        # backdated so only the frozen EOF can keep it out of the operations.
        rows = [claude("user", "Synthetic", cwd="/synthetic/repo"), dict(tool, timestamp=args.as_of)]
        prefix = "".join(json.dumps(row) + "\n" for row in rows).encode()
        extra = (json.dumps(tool) + "\n").encode()
        if archive:
            prefix, extra = gzip.compress(prefix), gzip.compress(extra)
        source.write_bytes(prefix)
        scan = module.domain_scan

        def mutate(path, *args):
            change(path, prefix, extra)
            return scan(path, *args)

        output = io.StringIO()
        with patch.object(module, "domain_scan", mutate), contextlib.redirect_stdout(output):
            self.assertEqual(module.run(args), 0)
        return json.loads(output.getvalue()), len(prefix)

    @staticmethod
    def append_row(path, prefix, extra):
        with path.open("ab") as handle:
            handle.write(extra)

    def test_domain_growth_ignores_appended_rows(self):
        summary, size = self.census_with_change(self.append_row)
        self.assertEqual(summary["grown_during_scan"], 1)
        self.assertEqual(json.loads((self.out / "coverage.json").read_text())["grown_during_scan"], 1)
        unit, = self.rows("domain-units.jsonl")
        self.assertEqual(unit["copies"][0]["size"], size)
        self.assertEqual(unit["operations"], [])

    def test_domain_growth_refuses_prefix_rewrite(self):
        with self.assertRaisesRegex(ValueError, "source changed"):
            self.census_with_change(lambda path, prefix, extra:
                                    path.write_bytes(prefix.replace(b"Synthetic", b"Rewritten") + extra))

    def test_domain_growth_refuses_truncation(self):
        with self.assertRaisesRegex(ValueError, "source changed"):
            self.census_with_change(lambda path, prefix, extra: path.write_bytes(prefix[:-1]))

    def test_domain_growth_refuses_replacement(self):
        def replace(path, prefix, extra):
            replacement = self.base / "replacement"
            replacement.write_bytes(prefix + extra)
            replacement.replace(path)

        with self.assertRaisesRegex(ValueError, "source (changed|replaced)"):
            self.census_with_change(replace)

    def test_domain_growth_refuses_archive_append(self):
        with self.assertRaisesRegex(ValueError, "source changed"):
            self.census_with_change(self.append_row, archive=True)

    def test_domain_growth_refuses_same_size_mtime_change(self):
        with self.assertRaisesRegex(ValueError, "source changed"):
            self.census_with_change(lambda path, prefix, extra: os.utime(path, (1, 1)))

    def test_second_pass_invalid_json(self):
        source = self.write(self.claude, "rewrite.jsonl", [claude("user", "first"), claude("user", "last")])
        original = source.read_bytes()
        spec = importlib.util.spec_from_file_location("condense_under_test", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        scan = module.scan

        def rewrite(*args):
            result = scan(*args)
            with source.open("r+b") as stream:
                stream.seek(original.index(b"\n") + 1)
                stream.write(b"!")
            return result

        args = argparse.Namespace(mode="all", mac="fixture", output_dir=self.out,
            claude_root=[self.claude], codex_root=[], max_record_bytes=32*1024*1024, text_bytes=4000)
        with patch.object(module, "scan", rewrite):
            self.assertEqual(module.run(args), 1)
        self.assertFalse(json.loads((self.out / "done.json").read_text())["complete"])
        self.assertEqual(self.rows("outcomes.jsonl")[-1]["outcome"], "invalid_json")
        self.assertEqual(len(self.rows("owner.jsonl")), 1)
        source.write_bytes(original)
        self.assertEqual(module.run(args), 0)
        self.assertTrue(json.loads((self.out / "done.json").read_text())["complete"])
        self.assertEqual(len(self.rows("owner.jsonl")), 2)

    def test_second_pass_short_read(self):
        source = self.write(self.claude, "short.jsonl", [claude("user", "first"), claude("user", "last")])
        spec = importlib.util.spec_from_file_location("condense_under_test", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        scan = module.scan

        def shorten(*args):
            result = scan(*args)
            source.write_bytes(source.read_bytes().splitlines(keepends=True)[0])
            return result

        args = argparse.Namespace(mode="all", mac="fixture", output_dir=self.out,
            claude_root=[self.claude], codex_root=[], max_record_bytes=32*1024*1024, text_bytes=4000)
        with patch.object(module, "scan", shorten):
            self.assertEqual(module.run(args), 1)
        self.assertFalse(json.loads((self.out / "done.json").read_text())["complete"])
        self.assertEqual(self.rows("outcomes.jsonl")[-1]["outcome"], "source_shrank")
        self.assertEqual(len(self.rows("owner.jsonl")), 1)
        self.assertEqual(module.run(args), 0)
        self.assertTrue(json.loads((self.out / "done.json").read_text())["complete"])

    def test_pass_two_vanished_file_is_not_published(self):
        source=self.write(self.claude, 'vanish.jsonl', [claude('user', 'Synthetic vanishing input')])
        spec=importlib.util.spec_from_file_location('condense_under_test', SCRIPT)
        module=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        original=module.resolve_meta
        def vanish(path, state, trail=()):
            result=original(path, state, trail)
            source.unlink()
            return result
        args=argparse.Namespace(mode='all', mac='synthetic-mac', output_dir=self.out,
            claude_root=[self.claude], codex_root=[], max_record_bytes=32*1024*1024, text_bytes=4000)
        with patch.object(module, 'resolve_meta', side_effect=vanish), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(module.run(args), 1)
        self.assertEqual(self.rows('session-inventory.jsonl'), [])
        self.assertEqual(json.loads((self.out/'census.json').read_text())['groups'], [])
        self.assertEqual(self.rows('outcomes.jsonl')[0]['outcome'], 'source_vanished')

    # Synthetic credential-shaped values, assembled from pieces so this file holds no
    # token-shaped literal for the repo's secret scan or publish guard to read.
    FILL = "Zq9x" * 10
    TAIL = "Qw8e" * 6
    KINDS = ("env-secret", "bare-secret", "livekit-key-id", "linear", "anthropic", "openai", "github",
             "slack", "aws", "jwt", "url-cred")

    def published(self):
        return "".join(p.read_text() for p in self.out.iterdir() if p.is_file())

    def assert_unpublished(self, *pieces):
        text = self.published()
        for piece in pieces:
            self.assertNotIn(piece, text)

    def module(self):
        spec = importlib.util.spec_from_file_location("condense_under_test", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def synthetic_values(self):
        f = self.FILL
        return {
            "env-secret": ("SYNTHETIC_" + "TOK" + "EN=", f[:24]),
            "linear": ("", "lin" + "_api_" + f[:24]),
            "anthropic": ("", "sk" + "-ant-" + f[:24]),
            "openai": ("", "sk" + "-proj-" + f[:24]),
            "github": ("", "gh" + "p_" + f[:36]),
            "slack": ("", "xo" + "xb-" + f[:24]),
            "aws": ("", "AK" + "IA" + "Z9Q8" * 4),
            "jwt": ("", "ey" + "J" + f[:22] + "." + f[:22] + "." + f[:12]),
            "livekit-key-id": ("", "AP" + "I" + f[:12]),
        }

    def test_credential_like_values_are_redacted_before_any_sheet(self):
        values = self.synthetic_values()
        turns = [claude("user", "synthetic note %s%s end" % pair) for pair in values.values()]
        livekit = values["livekit-key-id"][1]
        # The gap the side scanner missed: a 15-char LiveKit id is too short for env-secret.
        turns.append(claude("user", "LIVEKIT_" + "API_KEY=" + livekit))
        github = values["github"][1]
        turns.append(claude("assistant", [dict(type="tool_use", id="leak", name="synthetic_exec", input={})]))
        turns.append(claude("user", [dict(type="tool_result", tool_use_id="leak", is_error=True,
                                          content="Exit code 1\nsynthetic output " + github)]))
        self.write(self.claude, "secrets.jsonl", turns)
        terminal = self.run_cli()
        expected = dict.fromkeys(self.KINDS, 0)
        expected.update({kind: 1 for kind in values})
        expected["livekit-key-id"] = 2
        expected["github"] = 2
        self.assertEqual(self.receipt()["redactions"], expected)
        self.assertEqual(json.loads((self.out / "census.json").read_text())["redactions"], expected)
        self.assertEqual(terminal["redacted"], sum(expected.values()))
        owners = [r["text"] for r in self.rows("owner.jsonl")]
        for (kind, (prefix, value)), text in zip(values.items(), owners):
            self.assertEqual(text, "synthetic note %s<redacted:%s:%d> end" % (prefix, kind, len(value)))
        self.assertEqual(owners[-1], "LIVEKIT_API_KEY=<redacted:livekit-key-id:15>")
        outcome = self.rows("outcomes.jsonl")
        self.assertTrue(outcome and all("<redacted:github:40>" in r["text"] for r in outcome))
        published = "".join(p.read_text() for p in self.out.iterdir() if p.is_file())
        for _, value in values.values():
            self.assertNotIn(value, published)
            self.assertNotIn(value[-12:], published)

    def test_redaction_precedes_truncation(self):
        github = self.synthetic_values()["github"][1]
        self.write(self.claude, "cut.jsonl", [claude("user", "note " + github)])
        self.run_cli("all", "--text-bytes", "20")
        row = self.rows("owner.jsonl")[0]
        self.assertEqual(row["text"], "note <redacted:githu")
        self.assertEqual(row["size_bytes"], len("note " + github))
        self.assertTrue(row["truncated"])

    def test_livekit_rule_spares_camelcase_and_longer_words(self):
        tail = self.FILL[:12]
        kept = ["APIConnections", "APIKeyManager", "My" + "API" + tail, "API" + tail + "9", "API" + "Connectionsxy"]
        body = " ".join(kept)
        self.write(self.claude, "words.jsonl", [claude("user", body)])
        self.run_cli()
        self.assertEqual(self.rows("owner.jsonl")[0]["text"], body)
        self.assertEqual(sum(self.receipt()["redactions"].values()), 0)

    def test_placeholders_survive_and_textless_modes_report_null(self):
        key = "SYNTHETIC_" + "SECRET="
        kept = [key + "your" + "_value_goes_here_now", key + "x" * 24, key + "EXAMPLE" + "_value_long_enough",
                key + "placeholder" + "_value_here", key + "${SYNTHETIC_" + "FROM_ENVIRONMENT}",
                "already <redacted:github:40> here"]
        self.write(self.claude, "safe.jsonl", [claude("user", line) for line in kept])
        self.run_cli()
        self.assertEqual([r["text"] for r in self.rows("owner.jsonl")], kept)
        self.assertEqual(sum(self.receipt()["redactions"].values()), 0)
        self.out = self.base / "census-only"
        terminal = self.run_cli("census")
        self.assertIsNone(self.receipt()["redactions"])
        self.assertNotIn("redacted", terminal)
        # Inventory rows carry record text, so inventory modes report counts too.
        self.out = self.base / "inventory-only"
        terminal = self.run_cli("inventory-census")
        self.assertEqual(self.receipt()["redactions"], dict.fromkeys(self.KINDS, 0))
        self.assertEqual(terminal["redacted"], 0)

    # Review round 1 (Codex): every finding has a test that fails on 06f5756.
    def test_r1_bare_and_any_case_assignments(self):
        f, t = self.FILL, self.TAIL
        self.write(self.claude, "bare.jsonl", [
            claude("user", "PASS" + "WORD=" + f[:24]),
            claude("user", 'db password: "' + t[:16] + '"'),
            claude("user", "client" + "Secret=" + f[:14] + t[:4]),
            claude("user", 'password: "settings.database.password" stays'),
        ])
        self.run_cli()
        self.assertEqual([r["text"] for r in self.rows("owner.jsonl")], [
            "PASSWORD=<redacted:env-secret:24>", 'db password: "<redacted:bare-secret:16>"',
            "clientSecret=<redacted:bare-secret:18>", 'password: "settings.database.password" stays'])
        self.assert_unpublished("Zq9x", "Qw8e")

    def test_r1_nested_json_arguments_and_escaped_slash(self):
        f, t = self.FILL, self.TAIL
        nested = json.dumps({"input": json.dumps({"payload": json.dumps({"SYNTHETIC_" + "TOKEN": f[:24]})})})
        self.write(self.codex, "nested.jsonl", [codex("session_meta", id="synthetic-nested"),
            codex("response_item", type="function_call", call_id="n1", name="synthetic_exec", arguments=nested),
            codex("response_item", type="custom_tool_call", call_id="n2", name="synthetic_exec",
                  input={"env": {"pass" + "word": t[:20]}}),
            message("user", '{"SYNTHETIC_' + 'TOKEN":"' + f[:10] + "\\/" + t[:16] + '"}')])
        self.run_cli()
        self.assert_unpublished("Zq9x", "Qw8e")
        self.assertEqual(self.receipt()["redactions"]["env-secret"], 2)
        self.assertEqual(self.receipt()["redactions"]["bare-secret"], 1)

    def test_r1_quoted_value_runs_to_its_closing_quote(self):
        self.write(self.claude, "bang.jsonl", [claude("user",
            'SYNTHETIC_' + 'SECRET="' + self.FILL[:24] + "!" + self.TAIL[:16] + '" end')])
        self.run_cli()
        self.assertEqual(self.rows("owner.jsonl")[0]["text"], 'SYNTHETIC_SECRET="<redacted:env-secret:41>" end')
        self.assert_unpublished("Qw8e")

    def test_r1_livekit_assignment_needs_no_digit(self):
        self.write(self.claude, "lk.jsonl", [claude("user", "LIVEKIT_" + "API_KEY=" + "AP" + "I" + "Qwer" * 3)])
        self.run_cli()
        self.assertEqual(self.rows("owner.jsonl")[0]["text"], "LIVEKIT_API_KEY=<redacted:livekit-key-id:15>")

    def test_r1_value_split_across_text_blocks_is_joined(self):
        github = self.synthetic_values()["github"][1]
        self.write(self.claude, "split.jsonl", [claude("user", [dict(type="text", text="note " + github[:16]),
                                                                dict(type="text", text=github[16:] + " end"),
                                                                dict(type="text", text="next block")])])
        self.write(self.codex, "split.jsonl", [codex("session_meta", id="synthetic-split"),
            codex("response_item", type="message", role="user", content=[
                dict(type="input_text", text="note " + github[:16]), dict(type="input_text", text=github[16:])])])
        self.run_cli()
        self.assertEqual(sorted(r["text"] for r in self.rows("owner.jsonl")),
                         ["note <redacted:github:40>", "note <redacted:github:40> end\nnext block"])
        self.assert_unpublished("Zq9x")

    def test_r1_inventory_fields_are_redacted(self):
        github = "gh" + "s_" + self.FILL[:36]
        self.write(self.codex, "repo.jsonl", [codex("session_meta", id="synthetic-repo",
            git=dict(repository_url="https://x-access-" + "token:" + github + "@github.com/o/r.git"))])
        self.write(self.codex, "url.jsonl", [codex("session_meta", id="synthetic-url",
            git=dict(repository_url="https://user:" + self.TAIL[:10] + "@example.invalid/r.git"))])
        for mode in ("inventory", "all"):
            self.out = self.base / mode
            self.run_cli(mode)
            self.assertEqual(sorted(r["repo"] for r in self.rows("session-inventory.jsonl")), [
                "https://user:<redacted:url-cred:10>@example.invalid/r.git",
                "https://x-access-token:<redacted:github:40>@github.com/o/r.git"])
            redactions = self.receipt()["redactions"]
            self.assertEqual((redactions["github"], redactions["url-cred"]), (1, 1))
            self.assert_unpublished("Zq9x", "Qw8e")

    def test_r1_short_jwt_header(self):
        f = self.FILL
        self.write(self.claude, "jwt.jsonl", [claude("user", "bearer " + "ey" + "J" + f[:17] + "." + f[:12] + "." + f[:12])])
        self.run_cli()
        self.assertEqual(self.rows("owner.jsonl")[0]["text"], "bearer <redacted:jwt:46>")

    def test_r1_placeholder_prefix_does_not_exempt_a_secret(self):
        self.write(self.claude, "your.jsonl", [claude("user", "SYNTHETIC_" + "TOKEN=" + "your" + self.FILL[:24])])
        self.run_cli()
        self.assertEqual(self.rows("owner.jsonl")[0]["text"], "SYNTHETIC_TOKEN=<redacted:env-secret:28>")

    def test_r1_key_file_paths_stay(self):
        kept = ["SSH_" + "KEY_PATH=/home/synthetic/.ssh/id_ed25519",
                "GOOGLE_APPLICATION_" + "CREDENTIALS=~/synthetic/service-account.json",
                "SIGNING_" + "KEY_FILE=./synthetic/release-signing.p12"]
        self.write(self.claude, "paths.jsonl", [claude("user", line) for line in kept])
        self.run_cli()
        self.assertEqual([r["text"] for r in self.rows("owner.jsonl")], kept)
        self.assertEqual(sum(self.receipt()["redactions"].values()), 0)

    def assert_linear_redaction(self, make_body, sizes):
        import time
        module = self.module()
        fastest = []
        for size in sizes:
            body = make_body(size)
            samples = []
            for _ in range(5):
                start = time.perf_counter()
                result = module.redact(body, Counter())
                samples.append(time.perf_counter() - start)
                self.assertEqual(result, body)
            # A busy machine can only add time, so the fastest run is the measure.
            fastest.append(min(samples))
        self.assertLess(fastest[1], 0.020)
        self.assertLess(fastest[1], 8 * fastest[0])

    def test_r1_long_uppercase_runs_redact_in_linear_time(self):
        import time
        self.assert_linear_redaction(lambda n: "A" * n, (1024, 4096))
        module = self.module()
        for body in ("A" * 32768, "PASSWORD" * 4096, "TOKEN_" * 5462, "Secret" * 5462):
            start = time.perf_counter()
            self.assertEqual(module.redact(body, Counter()), body)
            self.assertLess(time.perf_counter() - start, 0.5)

    def test_r2_only_exact_placeholders_are_spared(self):
        key = "PASS" + "WORD="
        kept = ["your-api-key", "your_token_here", "your_password_here", "x" * 24, "$" + "{SYNTHETIC_VARIABLE}"]
        values = [prefix + "AbCd" * 6 for prefix in ("your", "example", "placeholder", "***")]
        self.write(self.claude, "exact.jsonl", [claude("user", key + v) for v in kept + values])
        self.run_cli()
        self.assertEqual(self.receipt()["redactions"]["env-secret"], len(values))
        self.assertEqual([r["text"] for r in self.rows("owner.jsonl")],
                         [key + v for v in kept] + [key + "<redacted:env-secret:%d>" % len(v) for v in values])

    def test_r2_lowercase_assignment_with_placeholder_prefix(self):
        key = "pass" + "word="
        self.write(self.claude, "bare.jsonl", [claude("user", key + "your" + "AbCd" * 6)])
        self.run_cli()
        self.assertEqual(self.rows("owner.jsonl")[0]["text"], key + "<redacted:bare-secret:28>")

    def test_r2_short_jwt_header_and_empty_claims_object(self):
        header = "ey" + "J" + self.FILL[:17]
        value = header + "." + "e30" + "." + self.TAIL
        self.write(self.claude, "claims.jsonl", [claude("user", value)])
        self.run_cli()
        self.assertEqual(self.rows("owner.jsonl")[0]["text"], "<redacted:jwt:49>")

    def test_r2_nested_escaped_slash_and_livekit(self):
        value = self.FILL[:10] + r"\/" + self.TAIL
        inner = '{"SYNTHETIC_' + 'TOKEN":"' + value + '","LIVEKIT_' + 'API_KEY":"AP' + 'I' + 'AbCd' * 3 + '"}'
        args = json.dumps({"input": json.dumps({"payload": inner})})
        self.write(self.codex, "nested.jsonl", [codex("session_meta", id="synthetic-nested"),
            codex("response_item", type="function_call", call_id="n", name="synthetic_exec", arguments=args)])
        self.run_cli()
        counts = self.receipt()["redactions"]
        self.assertEqual((counts["env-secret"], counts["livekit-key-id"]), (1, 1))
        outer = json.loads(self.rows("sessions.jsonl")[0]["text"])
        fields = json.loads(json.loads(outer["input"])["payload"])
        self.assertTrue(fields["SYNTHETIC_TOKEN"].startswith("<redacted:env-secret:"))
        self.assertEqual(fields["LIVEKIT_API_KEY"], "<redacted:livekit-key-id:15>")
        self.assert_unpublished("Zq9x", "Qw8e", "AbCd")

    def test_r2_quoted_value_includes_spaces_and_inner_quotes(self):
        key = "PASS" + 'WORD="'
        value = self.FILL[:24] + r"""! ' \" """ + self.TAIL
        self.write(self.claude, "quotes.jsonl", [claude("user", key + value + '" end')])
        self.run_cli()
        self.assertEqual(self.receipt()["redactions"]["env-secret"], 1)
        self.assertEqual(self.rows("owner.jsonl")[0]["text"], key + '<redacted:env-secret:%d>" end' % len(value))
        self.assert_unpublished("Qw8e")

    def test_r2_split_across_multiple_blocks_and_long_values(self):
        github = self.synthetic_values()["github"][1]
        parts = ["note " + github[:10], github[10:20], github[20:] + " end", "next block",
                 "PASS" + "WORD=" + self.FILL * 8, self.TAIL + " end"]
        self.write(self.claude, "blocks.jsonl", [claude("user", [dict(type="text", text=p) for p in parts])])
        self.run_cli()
        for sheet in ("owner.jsonl", "sessions.jsonl"):
            self.assertEqual(self.rows(sheet)[0]["text"],
                             "note <redacted:github:40> end\nnext block\nPASSWORD=<redacted:env-secret:344> end")
        self.assert_unpublished("Zq9x", "Qw8e")

    def test_r2_inventory_token_without_username(self):
        url = "https://" + self.TAIL + "@github.com/o/r.git"
        github = self.synthetic_values()["github"][1]
        self.write(self.codex, "url.jsonl", [codex("session_meta", id="synthetic-url",
            cwd="/home/synthetic/" + github, git=dict(repository_url=url))])
        for mode in ("inventory", "inventory-census", "all"):
            self.out = self.base / mode
            self.assertEqual(self.run_cli(mode)["redacted"], 2)
            row = self.rows("session-inventory.jsonl")[0]
            self.assertEqual(row["repo"], "https://<redacted:url-cred:24>@github.com/o/r.git")
            self.assertEqual(row["cwd"], "/home/synthetic/<redacted:github:40>")
            self.assertEqual(self.receipt()["redactions"]["url-cred"], 1)
            self.assert_unpublished("Zq9x", "Qw8e")

    def test_r2_adjacent_assistant_text_blocks(self):
        github = self.synthetic_values()["github"][1]
        parts = ["before", github[:16], github[16:] + " end", "after"]
        self.write(self.claude, "agent.jsonl", [claude("assistant", [dict(type="text", text=p) for p in parts])])
        self.run_cli()
        self.assertEqual([row["text"] for row in self.rows("sessions.jsonl")],
                         ["before", "<redacted:github:40> end", "after"])
        self.assertEqual(self.receipt()["redactions"]["github"], 1)
        self.assert_unpublished("Zq9x")

    def test_1596_unquoted_suffix(self):
        prefix = "PASS" + "WORD="
        after = " This sentence stays."
        values = [self.FILL[:20] + sep + self.TAIL[:12] for sep in (";", ",", "(", "\\")]
        self.write(self.claude, "unquoted.jsonl", [
            claude("user", prefix + v + after) for v in values])
        self.assertEqual(self.run_cli()["redacted"], len(values))
        self.assertEqual(self.receipt()["redactions"]["env-secret"], len(values))
        rows = self.rows("sessions.jsonl")
        self.assertEqual(len(rows), len(values))
        for row in rows:
            with self.subTest(line=row["raw_line"]):
                self.assertTrue(row["text"] == prefix + "<redacted:env-secret:33>" + after)

    def test_1596_assignment_names(self):
        names = ["access_" + "token=", '"client_' + 'secret": "', '"refresh_' + 'token": "',
                 "db_pass" + "word=", "x-api-" + "key: ", "https://host/?access_" + "token="]
        kept = ["max_tokens=4096", "token_count=12", "tokenizer=cl100k"]

        def bodies(value):
            return [name + value + ('"' if name.endswith('"') else '') for name in names] + kept

        self.write(self.claude, "names.jsonl", [claude("user", b) for b in bodies(self.FILL[:24])])
        self.assertEqual(self.run_cli()["redacted"], len(names))
        self.assertEqual(self.receipt()["redactions"]["bare-secret"], len(names))
        self.assertTrue([r["text"] for r in self.rows("owner.jsonl")] == bodies("<redacted:bare-secret:24>"))

    def test_1596_url_userinfo(self):
        schemes = ["postgresql", "redis", "mongodb+srv", "amqp", "ftp", "custom.1-test"]
        prefixes = [s + "://" + (":" if s == "redis" else "user:") for s in schemes]
        prefixes.append("git+ssh://")

        def bodies(value):
            return [p + value + "@host/db" for p in prefixes] + ["https://host/path?x=1"]

        self.write(self.claude, "urls.jsonl", [claude("user", b) for b in bodies(self.FILL[:20])])
        self.assertEqual(self.run_cli()["redacted"], len(prefixes))
        self.assertEqual(self.receipt()["redactions"]["url-cred"], len(prefixes))
        self.assertTrue([r["text"] for r in self.rows("owner.jsonl")] == bodies("<redacted:url-cred:20>"))

    def test_1596_claude_record_seams(self):
        def part(role, ident, body):
            row = claude(role, body)
            row["message"]["id"] = ident
            return row

        value = self.synthetic_values()["github"][1]
        self.write(self.claude, "seams.jsonl", [
            part("assistant", "a", [dict(type="text", text="before"), dict(type="text", text=value[:16])]),
            part("assistant", "a", [dict(type="text", text=value[16:] + " end"), dict(type="text", text="after")]),
            part("user", "b", "note " + value[:3]), part("user", "b", value[3:11]),
            part("user", "b", value[11:] + " end"),
            part("assistant", "c", "PASS" + "WORD="), part("assistant", "d", "ordinary-text-before"),
            part("assistant", "d", "another line"),
        ])
        self.assertEqual(self.run_cli()["redacted"], 2)
        self.assertEqual(self.receipt()["redactions"]["github"], 2)
        self.assertEqual([(r["raw_line"], r["text"]) for r in self.rows("sessions.jsonl")], [
            (1, "before"), (1, "<redacted:github:40> end"), (2, "after"), (3, "note <redacted:github:40> end"),
            (6, "PASSWORD="), (7, "ordinary-text-before"), (8, "another line")])
        self.assertEqual(self.rows("session-inventory.jsonl")[0]["owner_turns"], 1)
        self.assert_unpublished("Zq9x")

    def test_1596_oversized_message_fails_closed(self):
        row = claude("assistant", "ordinary text")
        row["message"]["id"] = "repeated"
        self.write(self.claude, "oversized.jsonl", [row] * 4097)
        self.assertEqual(self.run_cli(expected=1)["file_errors"], 1)
        self.assertFalse(json.loads((self.out / "done.json").read_text())["complete"])
        self.assertEqual(self.rows("sessions.jsonl"), [])
        self.assertEqual(self.rows("outcomes.jsonl")[0]["outcome"], "message_too_large")

    def test_1596_jwt_linear_time(self):
        self.assert_linear_redaction(lambda n: (("ey" + "J") * (n // 3 + 1))[:n], (4000, 16000))
        for boundary in ("\\n", "\\n-", "\n-"):
            prefix = boundary + "ey" + "J"
            with self.subTest(boundary=boundary):
                self.assert_linear_redaction(lambda n: prefix * (n // len(prefix)), (4000, 16000))
                self.assert_linear_redaction(lambda n: prefix + "a" * n, (4000, 16000))

    def check_removed_jwt(self, root, rows, diff):
        self.write(root, "diff.jsonl", rows)
        self.run_cli()
        jwt = self.synthetic_values()["jwt"][1]
        self.assertTrue(jwt not in self.published(), "removed JWT published")
        results = [r["text"] for r in self.rows("sessions.jsonl") if r["kind"] == "tool_result"]
        self.assertEqual(results, [diff.replace(jwt, "<redacted:jwt:61>")])
        self.assertEqual(self.receipt()["redactions"]["jwt"], 1)

    def test_1599_claude_removed_jwt(self):
        diff = "@@ -1 +1 @@\r\n-" + self.synthetic_values()["jwt"][1] + "\r\n+replacement"
        self.check_removed_jwt(self.claude, [
            claude("assistant", [dict(type="tool_use", id="d", name="Bash", input={"command": "git diff"})]),
            claude("user", [dict(type="tool_result", tool_use_id="d", content=diff)])], diff)

    def test_1599_codex_removed_jwt(self):
        diff = json.dumps({"output": "@@ -1 +1 @@\n-" + self.synthetic_values()["jwt"][1] + "\n+replacement"})
        self.check_removed_jwt(self.codex, [
            codex("session_meta", id="synthetic-diff"),
            codex("response_item", type="function_call", name="shell", call_id="d",
                  arguments=json.dumps({"cmd": "git diff"})),
            codex("response_item", type="function_call_output", call_id="d", output=diff)], diff)

    def test_1599_initial_removed_jwt(self):
        jwt = self.synthetic_values()["jwt"][1]
        self.write(self.claude, "initial.jsonl", [claude("user", "-" + jwt)])
        self.run_cli()
        self.assertTrue(jwt not in self.published(), "initial JWT published")
        self.assertEqual(self.rows("owner.jsonl")[0]["text"], "-<redacted:jwt:61>")
        self.assertEqual(self.receipt()["redactions"]["jwt"], 1)

    def test_1599_midword_jwt(self):
        jwt = self.synthetic_values()["jwt"][1]
        module = self.module()
        for prefix in ("a-", "a_"):
            counts = Counter()
            self.assertTrue(module.redact(prefix + jwt, counts) == prefix + jwt)
            self.assertEqual(counts, {})

    def test_1599_jwt_tool_input(self):
        jwt = self.synthetic_values()["jwt"][1]
        inputs = ["header" + sep + jwt + "\n" for sep in ("\n", "\t", "\r")]
        self.write(self.claude, "write.jsonl", [
            claude("assistant", [dict(type="tool_use", id=str(i), name="Write", input={"content": body})])
            for i, body in enumerate(inputs)])
        self.run_cli()
        for row, body in zip(self.rows("sessions.jsonl"), inputs):
            with self.subTest(line=row["raw_line"]):
                self.assertTrue(jwt not in row["text"])
                self.assertEqual(json.loads(row["text"])["content"], body.replace(jwt, "<redacted:jwt:61>"))
        self.assertEqual(self.receipt()["redactions"]["jwt"], len(inputs))

    def test_1599_jwt_heredoc(self):
        jwt = self.synthetic_values()["jwt"][1]
        args = json.dumps({"cmd": "cat <<EOF\n" + jwt + "\nEOF"})
        self.write(self.codex, "call.jsonl", [codex("session_meta", id="synthetic-call"),
            codex("response_item", type="function_call", call_id="c", name="shell", arguments=args)])
        self.run_cli()
        body = self.rows("sessions.jsonl")[0]["text"]
        self.assertTrue(jwt not in body)
        self.assertEqual(body, args.replace(jwt, "<redacted:jwt:61>"))
        self.assertEqual(self.receipt()["redactions"]["jwt"], 1)

    def test_1599_url_last_at(self):
        prefix = "postgresql" + "://user:"
        password = self.FILL[:10] + "@" + self.TAIL[:10]
        suffix = "@host/db"
        self.write(self.claude, "url.jsonl", [claude("user", prefix + password + suffix)])
        self.run_cli()
        self.assertEqual(self.receipt()["redactions"]["url-cred"], 1)
        self.assertTrue(self.rows("owner.jsonl")[0]["text"] ==
                        prefix + "<redacted:url-cred:%d>" % len(password) + suffix)
        self.assert_unpublished("Zq9x", "Qw8e")

    def test_1599_url_user_at(self):
        cases = [("alice@corp.example", self.FILL[:20], "host/db"),
                 ("admin@server", self.FILL[:20], "server.postgres.example:5432/db"),
                 ("alice@corp", self.FILL[:8] + "@" + self.TAIL[:8], "host/db")]
        module = self.module()
        for user, password, host in cases:
            with self.subTest(user=user):
                prefix = "postgresql://" + user + ":"
                counts = Counter()
                out = module.redact(prefix + password + "@" + host, counts)
                self.assertTrue(password not in out, "URL password published")
                self.assertTrue(out == prefix + "<redacted:url-cred:%d>@" % len(password) + host)
                self.assertEqual(counts, {"url-cred": 1})

    def test_1599_url_controls(self):
        kept = ["http://localhost:3000/a@b", "ssh://git@github.com/o/r", "ssh://git@github.com:22/o/r",
                "https://user@host/x", "https://host:8443/path", "https://host/path?x=1",
                "mailto:bob@example.com", "git@github.com:o/r.git"]
        self.write(self.claude, "urls.jsonl", [claude("user", line) for line in kept])
        self.run_cli()
        self.assertEqual([r["text"] for r in self.rows("owner.jsonl")], kept)
        self.assertEqual(sum(self.receipt()["redactions"].values()), 0)

    def test_1599_secret_key_names(self):
        pairs = [("aws_secret_" + "access_key = ", self.FILL), ("secret_" + "key=", self.TAIL)]
        kept = ["token_budget=1234567890123", "max_tokens=4096", "token_count=12", "tokenizer=cl100k"]
        self.write(self.claude, "names.jsonl", [
            claude("user", body) for body in [name + val for name, val in pairs] + kept])
        self.run_cli()
        rows = self.rows("owner.jsonl")
        self.assertEqual([row["text"] for row in rows[len(pairs):]], kept)
        for row, (name, val) in zip(rows, pairs):
            with self.subTest(name=name):
                self.assertTrue(row["text"] == name + "<redacted:bare-secret:%d>" % len(val))
        self.assertEqual(self.receipt()["redactions"]["bare-secret"], len(pairs))

    def test_1599_tool_input_assignments(self):
        names = ["pass" + "word: ", "api_" + "key="]
        self.write(self.claude, "write.jsonl", [
            claude("assistant", [dict(type="tool_use", id=str(i), name="Write",
                                      input={"content": "header\n" + name + self.TAIL + " end"})])
            for i, name in enumerate(names)])
        self.run_cli()
        for row, name in zip(self.rows("sessions.jsonl"), names):
            with self.subTest(name=name):
                self.assertTrue(self.TAIL not in row["text"])
                self.assertEqual(json.loads(row["text"])["content"], "header\n" + name + "<redacted:bare-secret:24> end")
        self.assertEqual(self.receipt()["redactions"]["bare-secret"], len(names))

    def test_1599_code_expressions(self):
        kept = ['api_' + 'key=os.getenv("X")', "connect(pass" + "word=args.password, host=h)",
                "tok" + "en = get_token(config)", "sign(sec" + "ret=self.secret)",
                "pass" + "word=getpass()", "tok" + "en=load(cfg,name)",
                "tok" + "en=load(cfg.name,'" + "a" * 11 + "'," + "1" * 6 + ")"]
        self.write(self.claude, "code.jsonl", [claude("user", line) for line in kept])
        self.run_cli()
        self.assertEqual([row["text"] for row in self.rows("owner.jsonl")], kept)
        self.assertEqual(sum(self.receipt()["redactions"].values()), 0)

    def test_1599_call_literals(self):
        password, api, token = "pass" + "word=", "api_" + "key=", "tok" + "en="
        cases = [(password, 'SecretStr("' + self.FILL[:20] + '")'),
                 (api, 'bytes.fromhex("' + "ab09" * 8 + '")'),
                 (password, "Summer(" + "2024" + self.FILL[:8] + ")"),
                 (token, "Wrap(" + self.FILL[:20] + "),"),
                 (token, "load(cfg,'" + "a" * 12 + "')"),
                 (token, "W(" + "1" * 7 + ")")]
        module = self.module()
        for index, (name, value) in enumerate(cases):
            with self.subTest(case=index):
                counts = Counter()
                out = module.redact(name + value, counts)
                self.assertTrue(value not in out, "call literal published")
                self.assertTrue(out == name + "<redacted:bare-secret:%d>" % len(value))
                self.assertEqual(counts, {"bare-secret": 1})

    def test_1600_setting_reads_survive(self):
        kept = [prefix + reader + "(" + quote + key + quote + ")"
                for prefix, reader, key in [("api_" + "key=", "os.getenv", "OPENAI_API_KEY"),
                                            ("tok" + "en=", "os.environ.get", "GITHUB_TOKEN")]
                for quote in ("'", '"')]
        self.write(self.claude, "settings.jsonl", [claude("user", line) for line in kept])
        self.run_cli()
        self.assertEqual([row["text"] for row in self.rows("owner.jsonl")], kept)
        self.assertEqual(sum(self.receipt()["redactions"].values()), 0)

    def test_1600_only_single_setting_literals(self):
        module = self.module()
        prefix = "tok" + "en="
        for call in ['Wrap("CORRECT_HORSE_BATTERY")', 'SecretStr("GITHUB_TOKEN")',
                     'other.getenv("GITHUB_TOKEN")', 'env("GITHUB_TOKEN","FAKE_DEFAULT")',
                     'env("GITHUB_TOKEN"+suffix)', 'env(f"GITHUB_TOKEN")',
                     'env("INVENTED__TOKEN")', 'env("INVENTED_KEY2")', 'env("invented_KEY")',
                     'env("INVENTEDTOKEN")', 'env("A_' + 'B' * 63 + '")']:
            with self.subTest(call=call):
                self.assertEqual(module.redact(prefix + call, Counter()),
                                 prefix + "<redacted:bare-secret:%d>" % len(call))

    def test_1600_reader_defaults_stay_hidden(self):
        module = self.module()
        for quote in ("'", '"'):
            for space in (" ", "", "\n    "):
                default = quote + "invented-default-value" + quote
                call = f"os.getenv({quote}GITHUB_TOKEN{quote},{space}{default})"
                with self.subTest(call=call):
                    counts = Counter()
                    prefix = "tok" + "en="
                    self.assertEqual(module.redact(prefix + call, counts),
                                     prefix + "<redacted:bare-secret:%d>" % len(call))
                    self.assertEqual(counts, {"bare-secret": 1})

    def test_1599_extra_jwt_segments(self):
        jwt = self.synthetic_values()["jwt"][1]
        values = [jwt + "." + self.TAIL[:16] + suffix for suffix in ("", "." + self.TAIL[:12])]
        self.write(self.claude, "segments.jsonl", [claude("user", value) for value in values])
        self.run_cli()
        self.assertEqual(self.receipt()["redactions"]["jwt"], len(values))
        for row, value in zip(self.rows("owner.jsonl"), values):
            with self.subTest(length=len(value)):
                self.assertTrue(row["text"] == "<redacted:jwt:%d>" % len(value))
        self.assertTrue("Qw8e" not in self.published())

    def test_r2_path_name_alone_is_not_a_path(self):
        key = "SSH_" + "KEY_PATH="
        path = "~/.ssh/id_ed25519"
        self.write(self.claude, "path.jsonl", [claude("user", key + path), claude("user", key + self.TAIL)])
        self.run_cli()
        self.assertEqual([r["text"] for r in self.rows("owner.jsonl")],
                         [key + path, key + "<redacted:env-secret:24>"])


if __name__ == "__main__":
    unittest.main()
