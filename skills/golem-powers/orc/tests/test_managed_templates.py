"""Public managed agents and templates must use the post-release recall modes."""
import json
import re
from pathlib import Path

import pytest

AGENTS = Path(__file__).resolve().parents[1] / "agents"
SKILLS = Path(__file__).resolve().parents[3]
VALID_MODES = {"context", "stats", "injections"}
CALL = re.compile(r"\b(?:mcp__brainlayer__)?brain_recall\s*\(([^)]*)\)", re.S)
MODE = re.compile(r"\bmode\s*[:=]\s*([\"'])((?:(?!\1).)*)\1", re.S)


def recall_modes(text):
    return [m.group(2) for call in CALL.finditer(text)
            if (m := MODE.search(call.group(1)))]


def test_deploy_t6_preserves_live_socket():
    rows = [line for line in (AGENTS / "deploy-local-prod.md").read_text().splitlines()
            if line.startswith("| T6 |")]
    assert len(rows) == 1, "Expected exactly one T6 row in deploy-local-prod.md"
    t6 = rows[0]
    assert "must be empty" not in t6
    assert "Never delete a live socket" in t6
    assert "lsof ~/.local/state/cmux/cmuxlayer-stated.sock" in t6
    assert "count distinct owner PIDs" in t6
    assert "isolated D45 probe daemons may coexist" in t6
    assert "If the socket is stale/unowned or has 2+ owners, STOP and report to the cmuxlayer lead" in t6
    assert "Never delete or recreate it yourself" in t6


@pytest.mark.parametrize("mode", ["context", "stats", "injections", "sessions", "summary"])
def test_mode_scanner_recognizes_qualified_and_multiline_calls(mode):
    text = f'mcp__brainlayer__brain_recall(\n mode="{mode}") brain_recall(mode: \'{mode}\')'
    # Qualified MCP names must be scanned as well as bare calls.
    assert recall_modes(text) == [mode, mode]


def managed_agent_files(root):
    """Agent docs under root; hidden folders (test .scratch homes) are not managed and may vanish mid-walk."""
    for path in root.rglob("*.md"):
        parts = path.relative_to(root).parts
        if "agents" in parts and not any(p.startswith(".") for p in parts):
            yield path


def test_agent_walk_skips_hidden_scratch_homes(tmp_path):
    (tmp_path / "x/agents").mkdir(parents=True)
    (tmp_path / "x/agents/a.md").write_text("ok")
    (tmp_path / "x/tests/.scratch/h/.claude/agents").mkdir(parents=True)
    (tmp_path / "x/tests/.scratch/h/.claude/agents/b.md").write_text("gone soon")
    assert [p.name for p in managed_agent_files(tmp_path)] == ["a.md"]


def test_all_managed_agent_recall_modes_are_valid():
    for path in managed_agent_files(SKILLS):
        text = path.read_text()
        invalid = set(recall_modes(text)) - VALID_MODES
        assert not invalid, f"{path.name}: unsupported recall modes {sorted(invalid)}"


def test_template_manifests_declare_exactly_the_placeholder_names():
    for path in (AGENTS / "templates").glob("*.md"):
        manifest = json.loads(path.with_suffix(".values.json").read_text())
        values = manifest["values"]
        names = [v["name"] for v in values]
        assert manifest["template"] == path.name
        assert len(names) == len(set(names))
        assert set(names) == set(re.findall(r"{{([A-Z][A-Z0-9_]*)}}", path.read_text()))
        for value in values:
            assert set(value) == {"name", "sensitive", "purpose"}
            assert isinstance(value["sensitive"], bool)
            assert value["purpose"]
