"""Run the actual workflow block with a recording Bun and two rendezvous files."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/golem-powers-skill-tests.yml"
HOOKS = "./scripts/tests/install-hooks.test.mjs ./scripts/tests/release-hooks.test.mjs"

BUN = """#!/bin/bash
set -eu
case "$*" in
  "test $HOOKS") side=hooks ;;
  *) side=rest ;;
esac
echo "$*" >> "$side.calls"
echo "$HOME|$TMPDIR" >> "$side.paths"
if [[ ! -f "$side.started" ]]; then
  bash "$side.sh"
fi
"""


@pytest.fixture
def bun_step(tmp_path):
    import yaml  # The ratchet collects this folder with a Python that has no PyYAML.

    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["script-tests"]["steps"]
    run, = [s["run"] for s in steps if s.get("name") == "bun suites"]
    if not shutil.which("timeout") and shutil.which("gtimeout"):
        (tmp_path / "timeout").symlink_to(shutil.which("gtimeout"))
    bun = tmp_path / "bun"
    bun.write_text(BUN)
    bun.chmod(0o755)
    return run


@pytest.mark.parametrize("failure", ["none", "hooks", "rest", "both"])
def test_bun_overlap(tmp_path, failure, bun_step):
    run = bun_step
    assert f"bun test {HOOKS}\n" in run
    # An extra path on the existing list must follow the same route.
    extra = "./scripts/tests/new.test.ts"
    run = run.replace("bun test ./scripts/tests/pr-sentinel", f"bun test {extra} ./scripts/tests/pr-sentinel")
    for side, peer in (("hooks", "rest"), ("rest", "hooks")):
        (tmp_path / f"{side}.sh").write_text(f"""
echo {side}-begin
touch {side}.started
until test -f {peer}.started; do
  (( SECONDS < 20 )) || exit 99
  sleep 0.05
done
echo {side}-end >&2
if [[ $FAILURE == {side} || $FAILURE == both ]]; then exit 17; fi
""")
    result = subprocess.run(["bash", "-e", "-c", run], cwd=tmp_path, text=True, capture_output=True,
                            env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path),
                                 "HOOKS": HOOKS, "FAILURE": failure}, timeout=60)
    assert result.returncode == int(failure != "none"), result
    paths = []
    for side in ("hooks", "rest"):
        rc = 17 if failure in (side, "both") else 0
        assert f"{side} exited {rc}\n{side}-begin\n{side}-end\n" in result.stdout
        locations = set((tmp_path / f"{side}.paths").read_text().splitlines())
        pair, = locations
        paths.extend(pair.split("|"))
    assert len(set(paths)) == 4 and all(Path(p).is_dir() and tmp_path in Path(p).parents for p in paths)
    if failure in ("rest", "both"):
        return
    inventory = json.loads((ROOT / "scripts/tests/fixtures/ci-split/command-inventory.json").read_text())
    expected = [arg for cmd in inventory["rows"]["script-tests/bun"] for arg in cmd.split() if arg.startswith("./")]
    assert (tmp_path / "hooks.calls").read_text().splitlines() == ["test " + HOOKS]
    calls = (tmp_path / "rest.calls").read_text().splitlines()
    actual = HOOKS.split() + [arg for cmd in calls for arg in cmd.split() if arg.startswith("./")]
    assert sorted(actual) == sorted(expected + [extra])
    assert len(actual) == len(set(actual))


@pytest.mark.parametrize("hung,peer", [("hooks", "rest"), ("rest", "hooks")])
def test_bun_timeout(tmp_path, bun_step, hung, peer):
    # A safety alarm bounds the fixture even on a workflow without a deadline.
    (tmp_path / "hang.py").write_text("""
import fcntl, signal
signal.alarm(20)
with open("child.lock", "w") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    print("child waiting", flush=True)
    signal.pause()
""")
    (tmp_path / f"{hung}.sh").write_text("echo starting >&2\npython3 hang.py\n")
    (tmp_path / f"{peer}.sh").write_text(f"touch {peer}.started\necho finished\n")
    result = subprocess.run(
        ["bash", "-e", "-c", bun_step.replace("15m", "12s")], cwd=tmp_path,
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path), "HOOKS": HOOKS},
        text=True, capture_output=True, timeout=60,
    )
    assert result.returncode == 1, result
    assert f"{hung} exited 137\nstarting\nchild waiting\n" in result.stdout
    assert f"{peer} exited 0\nfinished\n" in result.stdout
    with (tmp_path / "child.lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
