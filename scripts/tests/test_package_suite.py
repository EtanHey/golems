"""Exercise the root script with real Bun and a single scratch heavy-suite slot."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
HELPER = Path("Gits/golems/.worktrees/hooks-live/scripts/hooks/heavy-suite.py")
# A Vite+ shim would download Bun again in every disposable HOME.
BUN = next((bun for directory in os.get_exec_path()
            if (bun := shutil.which("bun", path=directory)) and Path(bun).resolve().name != "vp"), None)


@pytest.fixture
def project(tmp_path):
    assert BUN, "Put a standalone Bun executable on PATH for the scratch project"
    shutil.copy(ROOT / "package.json", tmp_path)
    (tmp_path / "scripts").mkdir()
    launcher = ROOT / "scripts/test-packages.sh"
    if launcher.exists():  # Also exercise the original inline package script.
        shutil.copy(launcher, tmp_path / "scripts")
    packages = tmp_path / "packages"
    packages.mkdir()
    (packages / "probe.test.js").write_text(
        'import {test} from "bun:test";\n'
        'test("slot probe", async () => {\n'
        '  await Bun.write("ran", "ok");\n'
        '  if (process.env.STATUS !== "0") process.exit(Number(process.env.STATUS));\n'
        '});\n'
        'if (process.env.FILTERED === "yes")\n'
        '  test("excluded by name", () => { throw Error("lost filter") });\n')
    (tmp_path / "outside.test.js").write_text('throw Error("outside packages");\n')
    return tmp_path


def run(project, *, host="Darwin", nested=False, missing=None, status=0, filtered=False):
    tools = project / "bin"
    tools.mkdir()
    if host != platform.system():
        uname = tools / "uname"
        uname.write_text(f"#!/bin/sh\necho {host}\n")
        uname.chmod(0o755)
    if missing != "python":
        (tools / "python3").symlink_to(sys.executable)
    helper = project / HELPER
    if missing != "helper":
        helper.parent.mkdir(parents=True)
        for name in (helper.name, "heavy_queue.py", "proc_identity.py"):
            shutil.copy(ROOT / "scripts/hooks" / name, helper.parent)

    (tools / "bun").symlink_to(BUN)
    for name in ("sh", "uname"):
        if not (tools / name).exists():
            (tools / name).symlink_to(shutil.which(name))
    child = dict(HOME=str(project), PATH=str(tools), STATUS=str(status),
                 CI="true", GOLEMS_HEAVY_SUITE_SLOTS="1", GOLEMS_HEAVY_MAX_LOAD="99999",
                 GOLEMS_HEAVY_MIN_FREE_GB="0", GOLEMS_HEAVY_MAX_WAIT_SECONDS="1",
                 GOLEMS_HEAVY_TIMEOUT_SECONDS="10", GOLEMS_HEAVY_LOCK=str(project / "suite.lock"))
    command = [BUN, "run", "test"]
    if filtered:
        child["FILTERED"] = "yes"
        command.extend(["--test-name-pattern", "slot probe"])
    if nested:
        # Let the real outer wrapper supply all admission evidence. Changing
        # only its home hides the receipt from the child while the slot is busy.
        if missing == "receipt":
            child["HOME"] = str(project / "outer")
            command = ["sh", "-c", 'HOME="$PWD" exec "$@"', "inner", *command]
        child["GOLEMS_HEAVY_PRE_PUSH"] = "1"
        command = [sys.executable, str(helper), "--", *command]
    return subprocess.run(command, cwd=project, env=child, input="", text=True,
                          capture_output=True, timeout=20)


@pytest.mark.parametrize("nested", [False, True])
def test_mac_uses_one_admission(project, nested):
    result = run(project, nested=nested)
    assert result.returncode == 0, result.stderr
    assert result.stderr.count("heavy-suite: QUEUED") == 1, result.stderr
    assert result.stderr.count("heavy-suite: SUITE START") == 1
    assert "exit=0 reason=child-exit cleanup=ok" in result.stderr
    assert json.loads((project / "suite.slot0.lock").read_text())["state"] == "done"
    assert (project / "ran").read_text() == "ok"
    if not nested:
        receipt, = (project / ".local/state/golems/runs").glob("*.cleanup.json")
        expected = b"bun test --no-env-file ./packages"
        assert json.loads(receipt.read_text())["cmd_sha256"] == hashlib.sha256(expected).hexdigest()


@pytest.mark.parametrize("missing", ["helper", "python", "receipt"])
def test_mac_refuses_without_verified_admission(project, missing):
    result = run(project, missing=missing, nested=missing == "receipt")
    assert result.returncode == 75, result.stderr
    assert "heavy-suite:" in result.stderr
    if missing == "receipt":
        assert "unverified nested admission" in result.stderr
    assert not (project / "ran").exists()


def test_busy_mac_slot_never_falls_back(project):
    with (project / "suite.slot0.lock").open("w") as slot:
        fcntl.flock(slot, fcntl.LOCK_EX)
        result = run(project)
    assert result.returncode == 75, result.stderr
    assert "slot wait timed out" in result.stderr
    assert not (project / "ran").exists()


@pytest.mark.parametrize("host", ["Linux", "Darwin"])
@pytest.mark.parametrize("status", [0, 7])
def test_child_status_and_arguments(project, host, status):
    result = run(project, host=host, missing="helper" if host == "Linux" else None,
                 status=status, filtered=True)
    assert result.returncode == status, result.stderr
    assert (project / "ran").read_text() == "ok"
    assert (project / "suite.slot0.lock").exists() == (host == "Darwin")
