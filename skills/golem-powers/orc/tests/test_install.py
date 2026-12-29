"""Global orc agents install tests; HOME always points inside this worktree."""

import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest


SKILL = Path(__file__).resolve().parents[1]
INSTALL = SKILL / "scripts" / "install.sh"
NAMES = ("brain-worker", "deploy-local-prod", "coach-mail", "visual-gatherer", "qa-video-runner", "video-gems")
BACKUP_DAY = "20310416"
SCRATCH = Path(__file__).resolve().parent / ".scratch"


@pytest.fixture
def home():
    root = SCRATCH / uuid.uuid4().hex
    path = root / "home"
    path.mkdir(parents=True)
    clock = root / "date"
    clock.write_text(f'#!/bin/sh\n[ "$1" = "+%Y%m%d" ] || exit 1\necho {BACKUP_DAY}\n')
    clock.chmod(0o755)
    yield path
    shutil.rmtree(root)
    if not any(SCRATCH.iterdir()):
        SCRATCH.rmdir()


def run_install(home, *args):
    return subprocess.run(
        ["bash", str(INSTALL), *args],
        env={"HOME": str(home), "PATH": f"{home.parent}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=30,
    )


def link(home, name):
    return home / ".claude" / "agents" / f"{name}.md"


def snapshot(root):
    state = {}
    for directory, dirs, files in os.walk(root):
        for name in dirs + files:
            path = Path(directory) / name
            if path.is_symlink():
                state[str(path)] = ("link", os.readlink(path), path.lstat().st_mtime_ns)
            elif path.is_file():
                state[str(path)] = ("file", path.read_bytes(), path.stat().st_mtime_ns)
            else:
                state[str(path)] = ("dir",)
    return state


def test_fresh_install_links_all_agents(home):
    result = run_install(home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(p.name for p in (home / ".claude/agents").iterdir()) == sorted(f"{n}.md" for n in NAMES)
    for name in NAMES:
        owner = SKILL.parent / {"coach-mail": "coach", "visual-gatherer": "qa-video", "qa-video-runner": "qa-video", "video-gems": "qa-video"}.get(name, "orc")
        target = owner / "agents" / f"{name}.md"
        assert link(home, name).is_symlink()
        assert os.readlink(link(home, name)) == str(target)
        assert f"[link] {link(home, name)}" in result.stdout


def test_rerun_is_no_op(home):
    assert run_install(home).returncode == 0
    before = snapshot(home)
    result = run_install(home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert snapshot(home) == before
    for name in NAMES:
        assert f"[keep] {link(home, name)}" in result.stdout


@pytest.mark.parametrize("name", NAMES)
def test_hand_placed_file_is_backed_up(home, name):
    original = link(home, name)
    original.parent.mkdir(parents=True)
    original.write_bytes(b"hand placed\n")
    result = run_install(home)
    backup = original.parent / f".{name}.md.bak-{BACKUP_DAY}"
    assert result.returncode == 0, result.stdout + result.stderr
    assert backup.read_bytes() == b"hand placed\n"
    assert original.is_symlink()
    assert f"[backup] {original}" in result.stdout


@pytest.mark.parametrize("name", NAMES)
def test_existing_backup_refuses_without_data_loss(home, name):
    original = link(home, name)
    original.parent.mkdir(parents=True)
    original.write_bytes(b"new hand placed\n")
    backup = original.parent / f".{name}.md.bak-{BACKUP_DAY}"
    backup.write_bytes(b"old backup\n")
    before = snapshot(home)
    result = run_install(home)
    assert result.returncode != 0
    assert snapshot(home) == before
    assert "[conflict]" in result.stdout


@pytest.mark.parametrize("hand_placed", [False, True])
def test_dry_run_changes_nothing(home, hand_placed):
    if hand_placed:
        original = link(home, "brain-worker")
        original.parent.mkdir(parents=True)
        original.write_bytes(b"hand placed\n")
    before = snapshot(home)
    result = run_install(home, "--dry-run")
    assert result.returncode == 0, result.stdout + result.stderr
    assert snapshot(home) == before
    assert "[dry-run]" in result.stdout


@pytest.mark.parametrize("name", NAMES)
def test_stale_symlink_is_replaced(home, name):
    original = link(home, name)
    original.parent.mkdir(parents=True)
    original.symlink_to(home / "missing-agent.md")
    result = run_install(home)
    assert result.returncode == 0, result.stdout + result.stderr
    owner = SKILL.parent / {"coach-mail": "coach", "visual-gatherer": "qa-video", "qa-video-runner": "qa-video", "video-gems": "qa-video"}.get(name, "orc")
    assert original.resolve() == owner / "agents" / f"{name}.md"
    assert "[unlink]" in result.stdout


def golems_checkout(home, *missing):
    root = home / "Gits/any-name"
    for proof in {"skills/catalog.json", "scripts/release/install.sh"} - set(missing):
        (root / proof).parent.mkdir(parents=True, exist_ok=True)
        (root / proof).touch()
    return root


@pytest.mark.parametrize("target", ["absolute", "relative"])
def test_retired_agent_link_goes_and_nothing_else(home, target):
    """The definition itself is gone from a new checkout: the link dangles."""
    retired = link(home, "orc-helper")
    retired.parent.mkdir(parents=True)
    root = golems_checkout(home) if target == "absolute" else Path("../..") / golems_checkout(home).relative_to(home)
    retired.symlink_to(root / "skills/golem-powers/orc/agents/orc-helper.md")
    before = snapshot(home)
    result = run_install(home, "--dry-run")
    assert snapshot(home) == before
    assert f"[dry-run] would remove retired agent link {retired}" in result.stdout
    result = run_install(home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not retired.is_symlink()
    assert f"[retired] {retired}" in result.stdout


@pytest.mark.parametrize("own", ["link", "file"])
def test_own_agent_with_a_retired_name_stays(home, own):
    mine = link(home, "orc-helper")
    mine.parent.mkdir(parents=True)
    mine.symlink_to(home / "notes/orc-helper.md") if own == "link" else mine.write_text("mine\n")
    before = snapshot(home)[str(mine)]
    result = run_install(home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert snapshot(home)[str(mine)] == before


@pytest.mark.parametrize("missing,skill", [
    (["skills/catalog.json", "scripts/release/install.sh"], "orc"),
    (["skills/catalog.json"], "orc"),
    (["scripts/release/install.sh"], "orc"),
    ([], "custom"),
])
def test_look_alike_agent_link_stays(home, missing, skill):
    mine = link(home, "orc-helper")
    mine.parent.mkdir(parents=True)
    target = golems_checkout(home, *missing) / f"skills/golem-powers/{skill}/agents/orc-helper.md"
    target.parent.mkdir(parents=True)
    target.write_text("mine\n")
    mine.symlink_to(target)
    result = run_install(home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert mine.read_text() == "mine\n"
    assert os.readlink(mine) == str(target)
