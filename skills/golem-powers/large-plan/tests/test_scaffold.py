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
