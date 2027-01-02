"""Pin the source-copy law and its scratch/test-fixture boundaries."""
from pathlib import Path

CONTRACT = Path(__file__).resolve().parents[2] / "skills/golem-powers/_shared/lifecycle/CONTRACT.md"


def test_runtime_directories_and_test_fixtures_have_distinct_rules():
    text = CONTRACT.read_text()
    assert "Runtime and scratch directories (sockets, HOME, state, caches) are NOT worktrees" in text
    assert "their own owned lane directory and their own disposition" in text
    assert "Test runners' own ephemeral OS-tmpdir fixtures" in text
    assert "mkdtemp" in text
    assert "Never redirect a test run's TMPDIR into a persistent tree" in text
    assert "hermetic tests assume no .env or other ancestors there" in text
    assert "not independently initialized repos" in text
    assert "text-enforced until a guard exists" in text
