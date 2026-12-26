"""Exercise the workflow and real lane runner with a recording Bun."""
import fcntl
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/golem-powers-skill-tests.yml"
MANIFEST = "scripts/ci/bun-suites.json"
EXTRA = "./scripts/tests/new.test.ts"

BUN = """#!/bin/bash
set -eu
case "$*" in
  "test ./scripts/tests/install-hooks.test.mjs") side=install-hooks ;;
  "test ./scripts/tests/release-hooks.test.mjs") side=release-hooks ;;
  *) side=other ;;
esac
echo "$*" >> "$RECORD/calls"
echo "$HOME|$TMPDIR" >> "$RECORD/paths"
[[ -d "$HOME" && -d "$TMPDIR" && "$HOME" == "$RECORD/"* && "$TMPDIR" == "$RECORD/"* ]] || exit 98
cd "$RECORD"
if [[ $side != other ]]; then
  bash "$side.sh"
fi
"""


@pytest.fixture
def bun_step(tmp_path):
    import yaml  # Collection also runs without PyYAML.

    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["script-tests"]["steps"]
    run, = [s["run"] for s in steps if s.get("name") == "bun suites"]
    assert run.strip() == "node scripts/ci/run-lanes.mjs scripts/ci/bun-suites.json"
    bun = tmp_path / "bun"
    bun.write_text(BUN)
    bun.chmod(0o755)
    manifest = json.loads((ROOT / MANIFEST).read_text())
    for unit in manifest["units"]:
        for target in unit["command"]:
            if target.startswith("./"):
                dest = tmp_path / target
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.symlink_to(ROOT / target)
    (tmp_path / "scripts/ci").mkdir()
    (tmp_path / "scripts/ci/run-lanes.mjs").symlink_to(ROOT / "scripts/ci/run-lanes.mjs")

    def execute(failure="none"):
        (tmp_path / MANIFEST).write_text(json.dumps(manifest))
        return subprocess.run(
            ["bash", "-e", "-c", run], cwd=tmp_path, text=True, capture_output=True, timeout=60,
            env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path),
                 "TMPDIR": str(tmp_path), "RECORD": str(tmp_path), "FAILURE": failure},
        )

    return manifest, execute


@pytest.mark.parametrize("failure", ["none", "install-hooks", "release-hooks", "both"])
def test_bun_overlap(tmp_path, failure, bun_step):
    manifest, execute = bun_step
    (tmp_path / EXTRA).touch()
    next(u for u in manifest["units"] if u["name"] == "pr-sentinel")["command"].append(EXTRA)
    for side, peer in (("install-hooks", "release-hooks"), ("release-hooks", "install-hooks")):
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
    result = execute(failure)
    assert result.returncode == int(failure != "none"), result
    for side in ("install-hooks", "release-hooks"):
        assert f"=== {side} ===\n{side}-begin\n{side}-end\n" in result.stdout
        if failure in (side, "both"):
            assert side in (result.stdout + result.stderr).split(f"{side}-end")[-1]
    paths = (tmp_path / "paths").read_text().splitlines()
    assert len(paths) == len(manifest["units"])
    assert len({path for pair in paths for path in pair.split("|")}) == 2 * len(paths)
    expected = [" ".join(unit["command"][1:]) for unit in manifest["units"]]
    assert sorted((tmp_path / "calls").read_text().splitlines()) == sorted(expected)


@pytest.mark.parametrize("hung,peer", [("install-hooks", "release-hooks"), ("release-hooks", "install-hooks")])
def test_bun_timeout(tmp_path, bun_step, hung, peer):
    manifest, execute = bun_step
    manifest["timeoutSeconds"] = 12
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
    result = execute()
    assert result.returncode == 1, result
    assert f"=== {hung} ===\nstarting\nchild waiting\n" in result.stdout
    assert hung in (result.stdout + result.stderr).split("child waiting")[-1]
    assert f"=== {peer} ===\nfinished\n" in result.stdout
    with (tmp_path / "child.lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
