"""Submit invented commands to the checkout's hook. No shell runs them."""

import json
from pathlib import Path
import subprocess
import sys

import pytest


HOOK = Path(__file__).resolve().parents[1] / "pre_tool_use.py"
NOTE = r"printf '%s\n' '- [02:30] reading samples' >> notes.md"
EXCERPT = "sed -n '2,4p;7p' src/report.py"
SEARCH = "rg -n -i '(drop part|truncate table).*samples|create table.*samples' src tests"


def request(tmp_path, command):
    payload = {"tool_name": "Bash", "cwd": str(tmp_path), "tool_input": {"command": command}}
    return subprocess.run(
        [sys.executable, "-I", "-B", str(HOOK)], input=json.dumps(payload),
        text=True, capture_output=True, cwd=tmp_path, timeout=20,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin",
             "GIT_GUARDIAN_LEDGER": str(tmp_path / "ledger")},
    )


@pytest.mark.parametrize("command", [
    NOTE + "\n" + EXCERPT + "; rg -n 'key|value' tests/report.py; " + SEARCH,
    NOTE + "\n" + SEARCH,
    NOTE + "; " + SEARCH,
    EXCERPT + "; " + SEARCH,
    SEARCH + "; " + EXCERPT,
    "grep -nEi 'drop table|truncate table' src/report.py",
    "git grep -i 'drop table;|truncate table' -- src; " + EXCERPT,
    'ag -i "truncate table" src',
    "ack -iw 'drop database' src",
    SEARCH,
])
def test_search_batch_treats_quoted_patterns_as_text(tmp_path, command):
    proc = request(tmp_path, command)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(proc.stdout) == {}


@pytest.mark.parametrize("command", [
    "psql -c 'truncate table samples'",
    "printf '%s' 'truncate table samples' | sqlite3 sample.db",
    "rg --pre filter 'truncate table' src",
    "rg 'truncate table' --pre=filter src",
    "git grep --open-files-in-pager=filter 'truncate table' -- src",
    "git grep -Ofilter 'truncate table' -- src",
    "ack --pager=filter 'truncate table' src",
    "ag --pager=filter 'truncate table' src",
    SEARCH + " | sh",
    SEARCH + " | psql",
    "grep 'drop table' src/report.py | sh",
    "git grep 'drop table' -- src | sh",
    "ack 'drop table' src | sh",
    "ag 'drop table' src | sh",
    NOTE + "\n" + EXCERPT + "; " + SEARCH + " | bash",
    "psql <<'END'\nTRUNCATE TABLE samples;\nEND",
    "sqlite3 sample.db <<< 'truncate table samples'",
    "psql <<'END'\n" + SEARCH + "\nEND",
    "psql -c 'truncate table samples'; " + SEARCH,
    SEARCH + "; sqlite3 sample.db 'drop table samples'",
    "rg -n 'samples' 'truncate table'",
    "rg -E 'truncate table' src",
])
def test_search_batch_preserves_database_refusals(tmp_path, command):
    proc = request(tmp_path, command)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    result = json.loads(proc.stdout)
    assert result["decision"] == "block"
    assert "(deleting database data)" in result["reason"]


def test_note_target_still_checked(tmp_path):
    proc = request(tmp_path, NOTE.replace("notes.md", ".env") + "\n" + SEARCH)
    assert proc.returncode == 2
    reason = json.loads(proc.stdout)["reason"]
    assert "secret" in reason.lower(), reason
