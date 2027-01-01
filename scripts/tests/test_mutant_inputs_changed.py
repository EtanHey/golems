"""The semantic-mutant CI step runs on PRs only when its inputs change."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DETECTOR = ROOT / "scripts" / "ci" / "mutant-inputs-changed.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "golem-powers-skill-tests.yml"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, text=True,
                          capture_output=True).stdout.strip()


def seed_repo(repo: Path, name: str) -> Path:
    git(repo, "init", "-q", "-b", "master")
    git(repo, "config", "user.email", "ci@example.com")
    git(repo, "config", "user.name", "t")
    seed = repo / name
    seed.parent.mkdir(parents=True, exist_ok=True)
    seed.write_text("base\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    return repo


@pytest.fixture(scope="module")
def readme_seed(tmp_path_factory):
    return seed_repo(tmp_path_factory.mktemp("base"), "README.md")


@pytest.fixture
def readme_repo(tmp_path, readme_seed):
    return shutil.copytree(readme_seed, tmp_path / "repo")


def repo_with_change(repo: Path, changed: str, *, rename_from: str | None = None) -> tuple[Path, str]:
    base = git(repo, "rev-parse", "HEAD")
    target = repo / changed
    target.parent.mkdir(parents=True, exist_ok=True)
    if rename_from:
        git(repo, "mv", rename_from, changed)
    else:
        target.write_text("change\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")
    return repo, base


def detect(repo: Path, base: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(DETECTOR), base], cwd=repo, text=True, capture_output=True)


@pytest.mark.parametrize("path", [
    "scripts/ci/pristine-harness.py",
    "scripts/tests/fixtures/pristine-harness/semantic-mutants.json",
    "scripts/tests/fixtures/codex-sessions/a b.jsonl",
    "skills/golem-powers/_shared/shell_parse.py",
    "skills/golem-powers/_shared/shell_parse_impl/substitutions.py",
    "skills/golem-powers/_shared/harness_paths.py",
    "skills/golem-powers/git-guardian/git_safety_impl/payloads.py",
    "skills/golem-powers/git-guardian/hooks/pre_tool_use.py",
    "skills/golem-powers/tmp-block/hooks/tmp_block_impl/rules.py",
    "scripts/repogolem/golem-dispatch.zsh",
    ".github/workflows/golem-powers-skill-tests.yml",
])
def test_relevant_paths_select_mutants(readme_repo, path):
    repo, base = repo_with_change(readme_repo, path)
    result = detect(repo, base)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "relevant=true"


@pytest.mark.parametrize("path", [
    "skills/golem-powers/weave/references/topology.md",
    "skills/golem-powers/git-guardian/SKILL.md",
    "packages/shared/package.json",
])
def test_unrelated_paths_skip_mutants(readme_repo, path):
    repo, base = repo_with_change(readme_repo, path)
    result = detect(repo, base)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "relevant=false"


def test_rename_out_of_a_relevant_path_selects_mutants(tmp_path):
    source = "skills/golem-powers/git-guardian/git_safety.py"
    repo, base = repo_with_change(seed_repo(tmp_path, source), "attic/old_safety.py", rename_from=source)
    assert detect(repo, base).stdout.strip() == "relevant=true"


def test_unknown_base_fails_instead_of_skipping(readme_repo):
    repo, _ = repo_with_change(readme_repo, "README2.md")
    result = detect(repo, "0" * 40)
    assert result.returncode != 0
    assert "relevant=false" not in result.stdout


def test_workflow_gates_only_the_mutant_step():
    workflow = WORKFLOW.read_text()
    assert "name: Python skill test suites" in workflow
    assert "schedule:" in workflow and "workflow_dispatch:" in workflow
    assert "scripts/ci/mutant-inputs-changed.sh" in workflow
    # The decision lives in the mutant-inputs job; the mutant shards run on its output.
    step = workflow.split("- name: Mutants needed", 1)[1].split("\n\n", 1)[0]
    assert "steps.mutant-paths.outputs.relevant == 'true'" in step
    assert "github.event_name == 'schedule'" in step
    assert "github.event_name == 'workflow_dispatch'" in step
    shards = workflow.split("\n  mutants:\n", 1)[1].split("\n\n  ", 1)[0]
    assert "if: needs.mutant-inputs.outputs.needed == 'true'" in shards
    assert "- name: Catch all required semantic policy mutants" in shards
    for gate in ("pristine-harness.py check-and-verify", "run-skill-tests.sh"):
        line = next(l for l in workflow.splitlines() if gate in l)
        assert "if:" not in line
