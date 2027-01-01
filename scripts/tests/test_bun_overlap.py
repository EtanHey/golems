"""Run install-hooks-1 and release-hooks with a recording Bun and two rendezvous files."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/golem-powers-skill-tests.yml"
HOOKS = "./scripts/tests/install-hooks.test.mjs"
REST = "./scripts/tests/release-hooks.test.mjs"

BUN = """#!/bin/bash
set -eu
case "$*" in
  "test $HOOKS") side=hooks ;;
  "test $REST") side=rest ;;
  *) exit 98 ;;
esac
[[ -d "$HOME" && -d "$TMPDIR" ]] || exit 97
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
    _, runner, manifest = run.split()
    data = json.loads((ROOT / manifest).read_text())
    assert data["ownHome"] is True and data["timeoutSeconds"] == 900
    install, = [u for u in data["units"] if u["name"] == "install-hooks-1"]
    release, = [u for u in data["units"] if u["name"] == "release-hooks"]
    data["units"] = [dict(install, seconds=1), dict(release, seconds=2)]
    helper = "scripts/tests/lib/node-home.mjs"
    for path in (runner, helper, manifest, HOOKS, REST):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    for path in (runner, helper):
        shutil.copyfile(ROOT / path, tmp_path / path)
    for path in (HOOKS, REST):
        (tmp_path / path).touch()
    (tmp_path / manifest).write_text(json.dumps(data))
    bun = tmp_path / "bun"
    bun.write_text(BUN)
    bun.chmod(0o755)
    return run


@pytest.mark.parametrize("cores,failure", [(1, "none"), (2, "none"), (2, "hooks"), (2, "rest"), (2, "both")])
def test_bun_overlap(tmp_path, cores, failure, bun_step):
    (tmp_path / "cores.mjs").write_text(f"""
import os from 'node:os';
import {{ syncBuiltinESMExports }} from 'node:module';
os.availableParallelism = () => {cores};
syncBuiltinESMExports();
""")
    run = bun_step.replace("node ", "node --import ./cores.mjs ", 1)
    for side, peer in (("hooks", "rest"), ("rest", "hooks")):
        barrier = "" if cores == 1 else f"""
until test -f {peer}.started; do
  (( SECONDS < 20 )) || exit 99
  sleep 0.05
done
"""
        (tmp_path / f"{side}.sh").write_text(f"""
echo {side}-begin
echo {side}-begin >> events
touch {side}.started
{barrier}
echo {side}-end >> events
echo {side}-end >&2
if [[ $FAILURE == {side} || $FAILURE == both ]]; then exit 17; fi
""")
    result = subprocess.run(["bash", "-e", "-c", run], cwd=tmp_path, text=True, capture_output=True,
                            env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "TMPDIR": str(tmp_path), "REST": REST,
                                 "HOOKS": HOOKS, "FAILURE": failure}, timeout=60)
    assert result.returncode == int(failure != "none"), result
    assert f"checks: units=2 lanes={cores} " in result.stdout
    if cores == 1:
        assert (tmp_path / "events").read_text().splitlines() == [
            "rest-begin", "rest-end", "hooks-begin", "hooks-end"]
    paths = []
    for side in ("hooks", "rest"):
        unit = "install-hooks-1" if side == "hooks" else "release-hooks"
        assert f"=== {unit} ===\n{side}-begin\n{side}-end\n" in result.stdout
        assert (f"FAIL {unit}: exit 17" in result.stderr) == (failure in (side, "both"))
        locations = set((tmp_path / f"{side}.paths").read_text().splitlines())
        pair, = locations
        paths.extend(pair.split("|"))
    assert len(set(paths)) == 4 and all(tmp_path in Path(p).parents for p in paths)
    assert not [p for p in paths if Path(p).exists()], "the runner clears its own folders"
    assert (tmp_path / "hooks.calls").read_text().splitlines() == ["test " + HOOKS]
    assert (tmp_path / "rest.calls").read_text().splitlines() == ["test " + REST]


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
    manifest = tmp_path / bun_step.split()[-1]
    data = json.loads(manifest.read_text())
    data["timeoutSeconds"] = 3
    manifest.write_text(json.dumps(data))
    result = subprocess.run(
        ["bash", "-e", "-c", bun_step], cwd=tmp_path,
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "TMPDIR": str(tmp_path), "REST": REST, "HOOKS": HOOKS},
        text=True, capture_output=True, timeout=60,
    )
    assert result.returncode == 1, result
    units = {"hooks": "install-hooks-1", "rest": "release-hooks"}
    assert f"FAIL {units[hung]}: timed out after 3s" in result.stderr
    assert f"=== {units[hung]} ===\nstarting\nchild waiting\n" in result.stdout
    assert f"=== {units[peer]} ===\nfinished\n" in result.stdout
    with (tmp_path / "child.lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
