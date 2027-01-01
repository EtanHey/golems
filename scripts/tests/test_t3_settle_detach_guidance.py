"""T3 child retirement preserves review work and explicitly targets the child."""

import json
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parents[2] / "skills/golem-powers"
SITES = [
    ("agent-routing/SKILL.md", "4. **Settle:**", "5. **Review rounds:**"),
    ("agent-routing/SKILL.md", "**Settle at the terminal state:**", "The implementer removes its own"),
    ("agent-routing/references/t3-native.md", "## 4. On wake:", "## 5. Review rounds"),
    ("large-plan/SKILL.md", "6. **Settle**", "7. **Scheduled-task threads**"),
    ("large-plan/adapters/capabilities.yaml", "  monitor_cleanup:", "  plan_mode:"),
    ("large-plan/workflows/collab.md", "**No watch cleanup**", "\n"),
    ("agent-routing/evals/evals.json", "result-available-merged-settle-unwatch", None),
    ("large-plan/evals/evals.json", "t3-lane-terminal-settle-now", None),
]


def anchored_site(text, path, start, end):
    offset = text.find(start)
    assert offset >= 0, f"{path}: missing anchor {start!r}"
    limit = text.find(end, offset + len(start))
    assert limit >= 0, f"{path}: missing anchor {end!r} after {start!r}"
    return text[offset:limit]


def site_text(path, start, end):
    text = (SKILLS / path).read_text()
    if end is None:
        matches = [e for e in json.loads(text)["evals"] if e.get("name") == start]
        assert len(matches) == 1, f"{path}: missing or duplicate eval {start!r}"
        return matches[0]["expected_output"]
    site = anchored_site(text, path, start, end)
    if path.endswith(".yaml"):
        # This adapter stores the cleanup rule as a JSON-compatible quoted scalar.
        return json.loads(site.split("t3:", 1)[1].strip())
    return site


def normalized(text):
    return " ".join(text.replace("`", "").split())


@pytest.mark.parametrize("path,start,end", SITES)
def test_t3_settle_detaches_provider_session(path, start, end):
    site = normalized(site_text(path, start, end))
    where = f"{path}: {start}"
    assert 't3_thread_organize {action: "settle", threadId: <childThreadId>}' in site, (
        f"{where} must settle the explicit childThreadId")
    assert "never omit threadid" in site.lower(), (
        f"{where} must forbid omitting threadId")
    assert "an omitted threadId settles the calling lead thread" in site, (
        f"{where} must explain the self-settle hazard")
    if start != "**Settle at the terminal state:**":
        assert "Goal Contract" in site, f"{where} must point to the worktree caveat"


@pytest.mark.parametrize("path,start,end", [SITES[3], SITES[4]], ids=["skill-step-6", "adapter-yaml"])
def test_terminal_state_cancels_then_unwatches_then_settles(path, start, end):
    site = normalized(site_text(path, start, end))
    steps = ("terminal state (PR merged or handed off", "task_cancel its taskId",
             "unwatch_pull_request its PR", 't3_thread_organize {action: "settle", threadId: <childThreadId>}')
    found = [site.find(step) for step in steps]
    assert -1 not in found, f"{path} must say {steps[found.index(-1)]!r}"
    assert found == sorted(found), f"{path} must keep this order: {' -> '.join(steps)}"


@pytest.mark.parametrize("text,missing", [("end", "start"), ("start", "end")])
def test_missing_anchor_is_an_actionable_assertion(text, missing):
    with pytest.raises(AssertionError, match=f"fixture.md: missing anchor '{missing}'"):
        anchored_site(text, "fixture.md", "start", "end")
