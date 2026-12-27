import os
from pathlib import Path
import subprocess

import pytest


SKILL = Path(__file__).resolve().parents[1]


def scaffold(directory, count):
    return subprocess.run(["bash", SKILL / "scripts/scaffold-plan.sh", directory, "sample", count],
                          env={"PATH": os.environ["PATH"]}, capture_output=True, text=True)


@pytest.mark.parametrize("name", ["README.md", "phase-2/README.md", "phase-2/findings.md", "phase-2"])
def test_scaffold_checks_all_destinations_before_writing(tmp_path, name):
    existing = tmp_path / name
    existing.parent.mkdir(exist_ok=True)
    existing.write_text("notes\n")
    before = set(tmp_path.rglob("*"))
    result = scaffold(tmp_path, "2")
    assert result.returncode != 0 and str(existing) in result.stderr
    assert result.stderr.startswith("Error:")
    assert set(tmp_path.rglob("*")) == before
    assert existing.read_text() == "notes\n"


def test_scaffold_leaves_dangling_destinations_alone(tmp_path):
    link = tmp_path / "README.md"
    link.symlink_to(tmp_path / "missing")
    result = scaffold(tmp_path, "1")
    assert result.returncode != 0 and "plan destination already exists" in result.stderr
    assert link.is_symlink() and not link.exists()
    assert not (tmp_path / "phase-1").exists()


@pytest.mark.parametrize("count", ["three", "0", "51", "3.5", "+1"])
def test_invalid_phase_count_creates_nothing(tmp_path, count):
    directory = tmp_path / "plan"
    result = scaffold(directory, count)
    assert result.returncode != 0 and "phase count" in result.stderr
    assert not directory.exists()


def test_padded_decimal_phase_count(tmp_path):
    assert scaffold(tmp_path, "008").returncode == 0
    assert len(list(tmp_path.glob("phase-*/findings.md"))) == 8


def test_phase_gatherer_follows_current_routing(tmp_path):
    assert scaffold(tmp_path, "1").returncode == 0
    for path in (tmp_path / "phase-1/README.md", SKILL / "workflows/scaffold.md"):
        line = next(line for line in path.read_text().splitlines() if line.startswith("- **Gatherer:**"))
        assert "`/agent-routing` § Gathering" in line
        assert ".gather." not in line
