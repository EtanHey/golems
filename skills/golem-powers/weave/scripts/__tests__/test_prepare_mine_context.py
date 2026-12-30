#!/usr/bin/env python3
"""Red/green tests for prepare-mine-context.py jsonl_line cites."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "prepare-mine-context.py"
FIXTURES = Path(__file__).resolve().parents[2] / "evals" / "fixtures" / "mine-context"


class PrepareMineContextLineNumbers(unittest.TestCase):
    def test_emits_jsonl_line_matching_raw_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jsonl = Path(tmp) / "fixture.jsonl"
            # line 1: noise, line 2: keyword hit we expect cited
            jsonl.write_text(
                '{"type":"assistant","message":{"content":"hello"}}\n'
                '{"type":"user","message":{"content":"Etan said this is wrong and needs a fix"}}\n'
            )
            ctx_dir = Path(tmp) / "ctx"
            session = {
                "label": "test/fixture",
                "src": str(jsonl),
                "source": "claude",
            }
            r = subprocess.run(
                [sys.executable, str(SCRIPT), "--ctx-dir", str(ctx_dir)],
                input=json.dumps(session),
                capture_output=True,
                text=True,
                check=True,
            )
            out_md = Path(r.stdout.strip())
            text = out_md.read_text()
            self.assertIn("jsonl_line=2", text)
            self.assertNotRegex(text, r"\[2\] USER:")  # old ambiguous format
            # grep line 2 in raw JSONL — content must match excerpt target
            line2 = jsonl.read_text().splitlines()[1]
            self.assertIn("wrong", line2)


class PrepareMineContextUserMessages(unittest.TestCase):
    def test_multiline_text_answer(self):
        call = dict(type="tool_use", id="q", name="AskUserQuestion")
        result = dict(type="tool_result", tool_use_id="q",
                      content='User has answered your questions: "Which?"="Please fix\nthe first example". You can now continue.')
        rows = [dict(type="assistant", message=dict(content=[call])),
                dict(type="user", message=dict(content=[result]))]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.jsonl"
            path.write_text("\n".join(map(json.dumps, rows)))
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--ctx-dir", tmp],
                input=json.dumps({"label": "sample", "src": str(path), "source": "claude"}),
                env={}, capture_output=True, text=True, check=True,
            )
            text = Path(proc.stdout.strip()).read_text()
            self.assertIn("**user_messages:** 1\n", text)
            self.assertIn("USER: Please fix\nthe first example", text)

    def test_counts_only_matched_dialog_replies(self):
        rows = [{"type": "user", "message": {"content": "hello"}}]
        for index, (name, value) in enumerate([
            ("voice_ask", {"transcript": "Please fix the first example"}),
            ("voice_ask", '┌─ voice_ask\n│ 🎤 "Please fix "this"\n│ and that"\n│ ↳ Archive: a1\n└─'),
            ("voice_ask", '┌─ voice_ask\n│ 🎙 No speech detected, but the captured audio was kept.\n│ ↳ Archive: a2\n└─'),
            ("voice_ask", "Timed out waiting for a reply"),
            ("voice_ask", "Recording stopped"),
            ("AskUserQuestion", "User has answered your questions: ignored"),
            ("AskUserQuestion", 'User has answered your questions: "Which?"="Please fix the "first" example". You can now continue.'),
            ("mcp__voicelayer__voice_ask", [{"type": "text", "text": '{"transcript":"yes"}'}]),
            ("AskUserQuestion", {"answers": {"wrong option": "Please fix the second example"}}),
            ("AskUserQuestion", {"questions": ["wrong option"], "answers": {}}),
            ("Read", {"transcript": "Please fix this unrelated output"}),
            ("voice_ask", '{"heard":false,"transcript":"ignored"}'),
        ]):
            call = {"type": "tool_use", "id": str(index), "name": name}
            result = {"type": "tool_result", "tool_use_id": str(index), "content": value}
            rows.append({"type": "assistant", "message": {"content": [call]}})
            row = {"type": "user", "message": {"content": [result]}}
            if value == "User has answered your questions: ignored":
                row["toolUseResult"] = {"answers": {"Which?": 'Please fix the "last" example'}}
            rows.append(row)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.jsonl"
            path.write_text("\n".join(map(json.dumps, rows)))
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--ctx-dir", tmp],
                input=json.dumps({"label": "sample", "src": str(path), "source": "claude"}),
                env={}, capture_output=True, text=True, check=True,
            )
            text = Path(proc.stdout.strip()).read_text()
            self.assertIn("**user_messages:** 7", text)
            self.assertIn('USER: Please fix "this"', text)
            self.assertNotIn("Archive", text)
            self.assertIn('USER: Please fix the "last" example', text)
            self.assertIn('USER: Please fix the "first" example', text)
            self.assertIn("USER: Please fix the second example", text)
            self.assertNotIn("USER: [tool_result]", text)

    def test_header_counts_only_operator_user_turns(self) -> None:
        fixture = FIXTURES / "user-message-count.jsonl"
        naive_count = sum(
            1 for line in fixture.read_text().splitlines() if json.loads(line).get("type") == "user"
        )
        self.assertEqual(naive_count, 13)

        with tempfile.TemporaryDirectory() as tmp:
            ctx_dir = Path(tmp) / "ctx"
            session = {
                "label": "test/user-message-count",
                "src": str(fixture),
                "source": "claude",
            }
            r = subprocess.run(
                [sys.executable, str(SCRIPT), "--ctx-dir", str(ctx_dir)],
                input=json.dumps(session),
                capture_output=True,
                text=True,
                check=True,
            )
            text = Path(r.stdout.strip()).read_text()
            self.assertRegex(text, r"(?m)^\*\*user_messages:\*\* 2$")


if __name__ == "__main__":
    unittest.main()
