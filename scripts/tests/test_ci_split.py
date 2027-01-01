"""The skill-test workflow runs its parts side by side and closes them with one rule.

Covers the closing rule (scripts/ci/parts-green.py), the mutant shards
(pristine-harness.py --shard) and the skill-suite shards (run-skill-tests.sh).
"""
from __future__ import annotations

import copy
import importlib.util
import json
from node_home import real_node
import os
import re
import runpy
import shutil
import site
import subprocess
import sys
import unittest
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PARTS_GREEN = ROOT / "scripts" / "ci" / "parts-green.py"
RUNNER = ROOT / "scripts" / "ci" / "run-skill-tests.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "golem-powers-skill-tests.yml"
MUTANTS = ROOT / "scripts" / "tests" / "fixtures" / "pristine-harness" / "semantic-mutants.json"
DRAFT_GATE = "github.event_name != 'pull_request' || github.event.pull_request.draft == false"

spec = importlib.util.spec_from_file_location("pristine", ROOT / "scripts/ci/pristine-harness.py")
harness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harness)


def small_env(**extra: str) -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C", **extra}


def closing(needs, *args: str) -> subprocess.CompletedProcess:
    env = small_env() if needs is None else small_env(NEEDS=needs if isinstance(needs, str) else json.dumps(needs))
    return subprocess.run([sys.executable, str(PARTS_GREEN), *args], env=env, text=True,
                          capture_output=True)


SKILL_ROWS = ("skills_1", "skills_2", "skills_3", "pristine")
SHARD_ROWS = ("shard_1", "shard_2", "shard_3", "shard_4")
PY_ARGS = (f"python-skill-tests={','.join(SKILL_ROWS)}", "mutant-inputs",
           f"mutants={','.join(SHARD_ROWS)}", "--not-needed", "mutants:mutant-inputs")


def rows_done(rows):
    return {row: "success" for row in rows}


def py_needs(parts="success", inputs="success", needed="true", mutants="success"):
    return {
        "python-skill-tests": {"result": parts, "outputs": rows_done(SKILL_ROWS)},
        "mutant-inputs": {"result": inputs, "outputs": {"needed": needed} if needed is not None else {}},
        "mutants": {"result": mutants, "outputs": rows_done(SHARD_ROWS) if mutants == "success" else {}},
    }


# --- closing rule -------------------------------------------------------------

@pytest.mark.parametrize("row", ["extra", "shard_1"])
def test_skipped_mutants_reject_outputs(row):
    needs = py_needs(needed="false", mutants="skipped")
    needs["mutants"]["outputs"] = {row: "success"}
    assert closing(needs, *PY_ARGS).returncode == 1


def test_all_parts_success_is_green():
    result = closing(py_needs(), *PY_ARGS)
    assert result.returncode == 0, result.stderr
    assert "ALL PARTS GREEN" in result.stdout


@pytest.mark.parametrize("bad", ["failure", "cancelled", "skipped", "timed_out", "", None])
def test_any_part_not_success_is_red(bad):
    for part in ("script-tests",):
        needs = {part: {"result": bad, "outputs": {}}} if bad is not None else {part: {}}
        result = closing(needs, part)
        assert result.returncode == 1, (bad, result.stdout)
    needs = py_needs(parts=bad) if bad is not None else {k: v for k, v in py_needs().items()
                                                          if k != "python-skill-tests"}
    assert closing(needs, *PY_ARGS).returncode == 1, bad


@pytest.mark.parametrize("needs", ["", "{}", "null", "[]", "not json", None])
def test_empty_or_unreadable_needs_is_red(needs):
    result = closing(needs, "script-tests")
    assert result.returncode == 1
    if needs != "{}":
        assert "no part results given" in result.stdout


def test_missing_part_is_red():
    result = closing({"other": {"result": "success"}}, "script-tests")
    assert result.returncode == 1
    assert "script-tests: missing" in result.stdout


def test_unlisted_extra_part_is_red():
    needs = {"script-tests": {"result": "success"}, "late": {"result": "failure"}}
    assert closing(needs, "script-tests").returncode == 1


def test_mutants_skipped_is_green_only_when_detector_said_not_needed():
    ok = closing(py_needs(needed="false", mutants="skipped"), *PY_ARGS)
    assert ok.returncode == 0, ok.stderr
    assert "not needed for this change" in ok.stdout
    # Skipped while the detector said needed, or the detector itself did not succeed: red.
    assert closing(py_needs(needed="true", mutants="skipped"), *PY_ARGS).returncode == 1
    for inputs in ("failure", "cancelled", "skipped"):
        assert closing(py_needs(inputs=inputs, needed="false", mutants="skipped"), *PY_ARGS).returncode == 1
    assert closing(py_needs(needed=None, mutants="skipped"), *PY_ARGS).returncode == 1
    assert closing(py_needs(needed="", mutants="skipped"), *PY_ARGS).returncode == 1
    # "Not needed" never excuses a failed or cancelled shard.
    for mutants in ("failure", "cancelled"):
        assert closing(py_needs(needed="false", mutants=mutants), *PY_ARGS).returncode == 1
    # Without --not-needed, a skipped mutants part is red even when not needed.
    assert closing(py_needs(needed="false", mutants="skipped"), *PY_ARGS[:3]).returncode == 1
    # The exemption is only for a skipped part: a "success" with no row outputs stays red.
    needs = py_needs(needed="false")
    needs["mutants"]["outputs"] = {}
    assert closing(needs, *PY_ARGS).returncode == 1


@pytest.mark.parametrize("value", [None, "", "failure", "cancelled", "skipped", "true", "Success"])
def test_each_expected_row_must_report_success_even_when_aggregate_says_success(value):
    for part, rows in (("python-skill-tests", SKILL_ROWS), ("mutants", SHARD_ROWS)):
        for row in rows:
            needs = py_needs()
            if value is None:
                del needs[part]["outputs"][row]
            else:
                needs[part]["outputs"][row] = value
            result = closing(needs, *PY_ARGS)
            assert result.returncode == 1, (part, row, value)
            assert f"{part} row {row}:" in result.stdout and "(needs success)" in result.stdout


def test_script_rows_reviewer_case_bun_row_never_ran():
    # The bun row and its step deleted: the aggregate still says success.
    args = ("script-tests=node,bun,python_1,python_2",)
    needs = {"script-tests": {"result": "success", "outputs": rows_done(("python_1", "python_2", "node"))}}
    result = closing(needs, *args)
    assert result.returncode == 1
    assert "script-tests row bun: missing or empty (needs success)" in result.stdout
    # Even with no outputs at all.
    assert closing({"script-tests": {"result": "success", "outputs": {}}}, *args).returncode == 1
    ok = {"script-tests": {"result": "success", "outputs": rows_done(("python_1", "python_2", "bun", "node"))}}
    assert closing(ok, *args).returncode == 0


def test_unexpected_row_output_is_red():
    needs = {"script-tests": {"result": "success",
                              "outputs": rows_done(("python_1", "python_2", "bun", "node", "extra"))}}
    result = closing(needs, "script-tests=node,bun,python_1,python_2")
    assert result.returncode == 1
    assert "rows not expected by this rule: extra" in result.stdout


def test_closing_rule_refuses_bad_arguments():
    for args, message in (((), "name every part"),
                          (("mutants", "--not-needed", "mutants"), "PART:DETECTOR"),
                          (("mutants", "--not-needed", "other:mutant-inputs"), "name every part"),
                          (("mutants", "--not-needed", "mutants:mutant-inputs"), "name every part"),
                          (("mutants=",), "bad part argument"),
                          (("mutants=a,,b",), "bad part argument"),
                          (("mutants=a,a",), "bad part argument"),
                          (("mutants", "mutants=a"), "bad part argument"),
                          (("=a",), "bad part argument")):
        result = closing(py_needs(), *args)
        assert result.returncode == 2 and message in result.stderr, (args, result.stderr)


# --- mutant shards --------------------------------------------------------------

def test_measured_mutant_deal_uses_current_median_and_stable_ties(tmp_path, monkeypatch):
    path = tmp_path / "seconds.json"
    monkeypatch.setattr(harness, "MUTANT_SECONDS", path, raising=False)
    rows = [{"id": name} for name in "abcdefg"]
    path.write_text(json.dumps(dict(a=1, b=8, c=7, d=4, e=2, retired=100)))

    def deal():
        return ["".join(row["id"] for row in harness.shard_mutants(rows, f"{i}/4"))
                for i in range(1, 5)]

    assert deal() == ["b", "c", "dg", "fea"]
    path.write_text("{}")
    assert deal() == ["ae", "bf", "cg", "d"]


def test_measured_mutant_deal_balances_recorded_seconds():
    rows = json.loads(MUTANTS.read_text())
    timings = json.loads(MUTANTS.with_name("mutant-seconds.json").read_text())
    assert timings and all(value > 0 for value in timings.values())
    measured = [row for row in rows if row["id"] in timings]
    loads = [sum(timings[row["id"]] for row in harness.shard_mutants(measured, f"{i}/4"))
             for i in range(1, 5)]
    assert max(loads) - min(loads) <= max(timings.values())


def test_mutant_shards_cover_the_real_list_once():
    mutants = json.loads(MUTANTS.read_text())
    for shards in (1, 2, 3, 4, 5, len(mutants)):
        seen = []
        for index in range(1, shards + 1):
            chosen = harness.shard_mutants(mutants, f"{index}/{shards}")
            assert chosen, (index, shards)
            seen.extend(row["id"] for row in chosen)
        assert sorted(seen) == sorted(row["id"] for row in mutants), shards
        assert len(seen) == len(set(seen)) == len(mutants), shards


@pytest.mark.parametrize("bad", ["0/4", "5/4", "4/0", "1", "a/4", "1/4/2", "-1/4", " 1/4", "01/4", ""])
def test_wrong_mutant_shard_is_refused(bad):
    with pytest.raises(ValueError):
        harness.shard_mutants(json.loads(MUTANTS.read_text()), bad)


def test_mutant_shard_with_no_mutant_is_refused():
    mutants = json.loads(MUTANTS.read_text())
    with pytest.raises(ValueError, match="no mutants"):
        harness.shard_mutants(mutants, f"{len(mutants) + 1}/{len(mutants) + 1}")


def test_cli_refuses_wrong_shard_without_waiting_for_the_fixture_lock(monkeypatch, capsys):
    over = len(json.loads(MUTANTS.read_text())) + 1
    cases = ((["mutation-proof", "--shard", "5/4"], "--shard must be K/N"),
             (["mutation-proof", "--shard", f"{over}/{over}"], "has no mutants"),
             (["check", "--shard", "1/4"], "--shard applies to mutation-proof only"))
    for args, message in cases:
        # The refusal comes before main() takes the shared fixture lock.
        monkeypatch.setattr(sys, "argv", ["pristine-harness.py", *args])
        monkeypatch.setattr(harness.fcntl, "flock", lambda *a, **k: pytest.fail("took the fixture lock"))
        with pytest.raises(SystemExit) as exit_info:
            harness.main()
        monkeypatch.undo()
        assert exit_info.value.code == 2, args
        assert message in capsys.readouterr().err, args


def test_cli_refusal_messages():
    over = len(json.loads(MUTANTS.read_text())) + 1
    for args, message in ((["mutation-proof", "--shard", "5/4"], "--shard must be K/N"),
                          (["mutation-proof", "--shard", f"{over}/{over}"], "has no mutants"),
                          (["check", "--shard", "1/4"], "--shard applies to mutation-proof only")):
        result = subprocess.run([sys.executable, str(ROOT / "scripts/ci/pristine-harness.py"), *args],
                                cwd=ROOT, env=small_env(), text=True, capture_output=True, timeout=60)
        assert result.returncode == 2, result.stderr
        assert message in result.stderr, result.stderr


# --- skill-suite shards ------------------------------------------------------------

FAKE_PYTHON = r"""#!/bin/sh
printf '%s\n' "${RUN_SKILL_TESTS_SHARD-unset}" >> "$CALLS.env"
printf '%s\n' "${RUN_SKILL_TESTS_PR-unset}" >> "$CALLS.env"
case " $* " in
  *" --collect-only "*)
    for f in $FILES; do printf '%s::test_a\n%s::test_b[x::y]\n' "$f" "$f"; done
    printf '../outside/plugin::warning\n'
    if [ -n "$COLLECT_FAIL" ]; then echo "ERROR collecting"; exit 2; fi
    printf '\n%s tests collected in 0.01s\n' "$(echo $FILES | wc -w)"
    ;;
  *) printf '%s\n' "$*" >> "$CALLS" ;;
esac
"""


def skill_tree(tmp_path: Path, n_files: int, n_evals: int) -> tuple[Path, list[str], list[str]]:
    runner = tmp_path / "scripts" / "ci" / RUNNER.name
    runner.parent.mkdir(parents=True)
    shutil.copy2(RUNNER, runner)
    for name in ("run-skill-shard.py", "skill-test-seconds.json"):
        source = RUNNER.with_name(name)
        if source.exists():
            shutil.copy2(source, runner.parent)
    suite = tmp_path / "skills" / "golem-powers" / "example" / "tests"
    suite.mkdir(parents=True)
    files = []
    for i in range(n_files):
        (suite / f"test_{i:02d}.py").write_text("# fixture\n")
        files.append(f"skills/golem-powers/example/tests/test_{i:02d}.py")
    evals = []
    for i in range(n_evals):
        path = tmp_path / "skills" / "golem-powers" / f"gate{i}" / "evals" / "run_suite.py"
        path.parent.mkdir(parents=True)
        path.write_text("# eval fixture\n")
        evals.append(str(path.relative_to(tmp_path)))
    fake = tmp_path / "python"
    fake.write_text(FAKE_PYTHON)
    fake.chmod(0o755)
    return runner, files, sorted(evals)


def run_shard(tmp_path, runner, files, shard, **extra):
    calls = tmp_path / f"calls-{shard.replace('/', '-')}"
    result = subprocess.run(["bash", str(runner)], cwd=tmp_path, text=True, capture_output=True,
                            env=small_env(PYTHON_BIN=str(tmp_path / "python"), CALLS=str(calls),
                                          FILES=" ".join(files), RUN_SKILL_TESTS_SHARD=shard, **extra))
    lines = calls.read_text().splitlines() if calls.exists() else []
    return result, lines


def test_skill_shards_run_every_file_and_eval_once(tmp_path):
    runner, files, evals = skill_tree(tmp_path, 7, 5)
    seen_files, seen_evals = [], []
    for index in (1, 2, 3):
        result, lines = run_shard(tmp_path, runner, files, f"{index}/3")
        assert result.returncode == 0, result.stderr
        pytest_calls = [l for l in lines if l.startswith("-m pytest")]
        assert len(pytest_calls) == 1 and pytest_calls[0].endswith(
            " -q -n 4 --dist=worksteal --durations=25 --durations-min=3")
        assert pytest_calls[0].split()[2:-6] == files[index - 1::3]
        assert [l for l in lines if not l.startswith("-m pytest")] == evals[index - 1::3]
        seen_files.extend(pytest_calls[0].split()[2:-6])
        seen_evals.extend(l for l in lines if not l.startswith("-m pytest"))
    assert sorted(seen_files) == files and len(seen_files) == len(set(seen_files))
    assert sorted(seen_evals) == evals and len(seen_evals) == len(set(seen_evals))


@pytest.mark.parametrize("hosted", [False, True])
def test_missing_xdist_defers_only_the_local_worksteal_case(monkeypatch, hosted):
    monkeypatch.setenv("GITHUB_ACTIONS", "true" if hosted else "false")
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    with pytest.raises(pytest.fail.Exception if hosted else pytest.skip.Exception, match="pytest-xdist"):
        require_xdist()


def require_xdist():
    if importlib.util.find_spec("xdist") is None:
        if os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("CI") == "true":
            pytest.fail("CI requires pytest-xdist for the four-worker worksteal check")
        pytest.skip("Install pytest-xdist to run the four-worker worksteal check locally")


def test_skill_shard_steals_queued_cases(tmp_path):
    require_xdist()
    # Hold case zero until the first idle worker shuts down. With 128 items
    # both schedulers initially queue cases 0..7 together (load sends eight,
    # worksteal sends 32). Only worksteal can move cases 2..7 afterwards.
    (tmp_path / "conftest.py").write_text("""
import fcntl

def pytest_xdist_setupnodes(config, specs):
    global gate
    gate = open("gate", "w")
    fcntl.flock(gate, fcntl.LOCK_EX)

def pytest_testnodedown(node, error):
    gate.close()
""")
    (tmp_path / "test_queue.py").write_text("""
import fcntl
from pathlib import Path
import pytest

@pytest.mark.parametrize("case", range(128))
def test_queue(case, worker_id):
    if case == 0:
        with open("gate") as gate:
            fcntl.flock(gate, fcntl.LOCK_SH)
    Path(f"case-{case}").write_text(worker_id)
""")
    result = subprocess.run(
        [sys.executable, str(RUNNER.with_name("run-skill-shard.py")), sys.executable,
         "1/1", "0", "1", "test_queue.py"],
        cwd=tmp_path, env=small_env(HOME=str(tmp_path), PYTHONUSERBASE=site.getuserbase()),
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    workers = [(tmp_path / f"case-{i}").read_text() for i in range(128)]
    print("First eight cases:", workers[:8])
    assert len(set(workers)) == 4
    assert workers[1] == workers[0]
    assert workers[0] not in workers[2:8], workers[:8]


def pr_tree(tmp_path, count, n_evals=0):
    runner, files, _ = skill_tree(tmp_path, count, n_evals)
    for relative in ("scripts/ci/python-suites-1.json", "scripts/ci/python-suites-2.json",
                     "scripts/ci/pr-pytest-shard.mjs", "scripts/lib/vendor/actions-yaml.generated.mjs",
                     "scripts/ratchet/python/.python-version", WORKFLOW.relative_to(ROOT)):
        dest = tmp_path / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        if (ROOT / relative).exists():
            shutil.copy2(ROOT / relative, dest)
    return runner, files, tmp_path / WORKFLOW.relative_to(ROOT)


@pytest.mark.parametrize("change", [
    "pr", "removed", "version", "packages", "selector", "node", "other-python",
    "missing-row", "push", "schedule", "local",
])
def test_pr_shards_keep_every_case_without_repeating_whole_files(tmp_path, change):
    runner, files, workflow_path = pr_tree(tmp_path, 3)
    text = WORKFLOW.read_text()
    owned = "scripts/tests/test_agent_browser.py"
    manifest = tmp_path / "scripts/ci/python-suites-1.json"
    data = json.loads(manifest.read_text())
    unit, = [u for u in data["units"] if owned in u["command"]]
    if change == "removed":
        data["units"].remove(unit)
    elif change == "selector":
        unit["command"].extend(["-k", "test_a"])
    elif change == "node":
        unit["command"][3] += "::test_a"
    elif change == "other-python":
        unit["command"][0] = "python3.9"
    manifest.write_text(json.dumps(data))
    edits = {
        "version": ("3.9\n            3.11", "3.9\n            3.12"),
        "packages": ("rich PyYAML", "PyYAML"),
        "missing-row": ("part: python-1,", "part: absent,"),
    }
    if change in edits:
        old, new = edits[change]
        assert old in text
        text = text.replace(old, new, 1)
    workflow_path.write_text(text)
    files += [owned, "scripts/tests/test_unlisted.py", "scripts/tests/test_workspace_lane.py",
              "scripts/tests/test_release_hook_bytecode.py"]
    env = dict(GITHUB_ACTIONS="false" if change == "local" else "true",
               GITHUB_EVENT_NAME=change if change in ("push", "schedule") else "pull_request")
    seen = []
    for index in range(1, 4):
        result, calls = run_shard(tmp_path, runner, files, f"{index}/3", **env)
        assert result.returncode == 0, result.stderr
        seen.append(calls[0].split()[2:-6])
    dedicated = set()
    if change in ("pr", "removed", "selector", "node", "other-python"):
        dedicated.update(files[-2:])
    if change == "pr":
        dedicated.add(owned)
    assert sorted(f for group in seen for f in group) == sorted(set(files) - dedicated)
    assert max(map(len, seen)) - min(map(len, seen)) <= 1
    def ids(paths):
        return {f"{f}::{case}" for f in paths for case in ("test_a", "test_b[x::y]")}

    assert ids(files) == ids(dedicated).union(*(ids(group) for group in seen))


@pytest.mark.parametrize("change", ["aligned", "lsof", "image", "depth", "exclude", "extra-apt", "services"])
def test_pr_shards_machine_parity(tmp_path, change):
    runner, files, path = pr_tree(tmp_path, 1)
    before, script = WORKFLOW.read_text().split("  script-tests:\n", 1)
    script, after = script.split("  script-tests-green:\n", 1)
    edits = {
        "lsof": ("apt-install.sh zsh jq lsof ffmpeg", "apt-install.sh zsh jq ffmpeg"),
        "image": ("runs-on: ubuntu-24.04", "runs-on: ubuntu-latest"),
        "depth": ("fetch-depth: ${{ matrix.depth }}", "fetch-depth: 1"),
        "exclude": ("      matrix:\n", "      matrix:\n        exclude: [{part: python-2}]\n"),
        "extra-apt": ("      - name: Python script suites 1",
                      "      - run: sudo apt-get install curl\n      - name: Python script suites 1"),
        "services": ("    steps:", "    services: {db: {image: postgres}}\n    steps:"),
    }
    if change in edits:
        old, new = edits[change]
        assert old in script
        script = script.replace(old, new, 1)
    path.write_text(before + "  script-tests:\n" + script + "  script-tests-green:\n" + after)
    rows = json.loads(INVENTORY.read_text())["python_units"]
    owned = sorted({arg for commands in rows
                    for command in commands if command.startswith("python -m pytest ")
                    for arg in command.split() if arg.endswith(".py")})
    assert len(owned) == 77
    assert "scripts/tests/test_guarded_remove_model_graph.py" in owned
    result, calls = run_shard(tmp_path, runner, files + owned, "1/1",
                              GITHUB_ACTIONS="true", GITHUB_EVENT_NAME="pull_request")
    assert result.returncode == 0, result.stderr
    assert sorted(calls[0].split()[2:-6]) == sorted(files if change == "aligned" else files + owned)


def test_pr_shards_balance_collected_cases_after_exclusions(tmp_path):
    runner, files, _ = pr_tree(tmp_path, 5)
    # Each occurrence adds two collected cases. One large file fills a shard.
    collected = files + [files[0]] * 3 + ["scripts/tests/test_agent_browser.py"] * 5
    loads = []
    for index in (1, 2):
        result, calls = run_shard(tmp_path, runner, collected, f"{index}/2",
                                  GITHUB_ACTIONS="true", GITHUB_EVENT_NAME="pull_request")
        assert result.returncode == 0, result.stderr
        loads.append(sum(collected.count(f) for f in calls[0].split()[2:-6]))
    assert loads == [4, 4]


def test_monitor_evals_collect_distinct_cases():
    folder = ROOT / "skills/golem-powers/collab-monitor/evals"
    names = unittest.defaultTestLoader.getTestCaseNames
    owners = names(runpy.run_path(str(folder / "owner-exit.py"))["OwnerExit"])
    hygiene = names(runpy.run_path(str(folder / "state-hygiene.py"))["StateHygiene"])
    assert owners and hygiene
    assert set(owners).isdisjoint(hygiene)


@pytest.mark.parametrize("path, samples", [
    ("m1-window-gate/tests/test_display_power.py", (57.57, 49.19)),
    ("human-confirm-gate/tests/test_false_positives.py", (38.32, 36.44)),
])
def test_skill_seconds_cover_measured_mean_over_four_workers(path, samples):
    # Each sample is one call on one of the four workers in a CI run.
    weights = json.loads(RUNNER.with_name("skill-test-seconds.json").read_text())["files"]
    assert weights[f"skills/golem-powers/{path}"] >= round(sum(samples) / len(samples) / 4)


def test_skill_seconds_inventory():
    data = json.loads(RUNNER.with_name("skill-test-seconds.json").read_text())
    assert data["perCase"] > 0
    assert data["files"]
    for path, seconds in data["files"].items():
        assert (ROOT / path).is_file(), path
        assert seconds >= 3, path


@pytest.mark.parametrize("parts", [3, 4])
def test_skill_seconds_membership_and_load(tmp_path, parts):
    runner, files, _ = pr_tree(tmp_path, 10)
    evals = []
    for i in range(5):
        path = f"skills/golem-powers/gate{i}/evals/run_suite.py"
        (tmp_path / path).parent.mkdir(parents=True)
        (tmp_path / path).touch()
        evals.append(path)
    # Two short collections dominate by time. A stale row cannot enter the run.
    weights = {files[-1]: 101, evals[-1]: 100, "removed.py": 200}
    runner.with_name("skill-test-seconds.json").write_text(json.dumps(
        {"files": weights, "perCase": 1}))
    seen = []
    for index in range(1, parts + 1):
        result, calls = run_shard(tmp_path, runner, files + [files[0]] * 4, f"{index}/{parts}",
                                  GITHUB_ACTIONS="true", GITHUB_EVENT_NAME="pull_request")
        assert result.returncode == 0, result.stderr
        paths = []
        for call in calls:
            paths.extend(call.split()[2:call.split().index("-q")] if call.startswith("-m pytest") else [call])
        if index == 1:
            assert paths == [files[-1]]
        if index == 2:
            assert paths == [evals[-1]]
        seen.extend(paths)
    assert sorted(seen) == sorted(files + evals)


@pytest.mark.parametrize("test_exit,eval_exit", [(0, 1), (1, 0), (1, 1), (0, 0)])
def test_skill_seconds_parallel_failures(tmp_path, test_exit, eval_exit):
    runner, files, _ = skill_tree(tmp_path, 1, 1)
    safe = tmp_path / "skills/golem-powers/coach/evals/run_suite.py"
    safe.parent.mkdir(parents=True)
    safe.touch()
    fake = tmp_path / "python"
    fake.write_text(r'''#!/bin/sh
case " $* " in
  *" --collect-only "*) echo "$FILES::test_a" ;;
  *" -m pytest "*)
    echo pytest-start
    case " $* " in *" --durations=25 --durations-min=3 "*) ;; *) exit 41 ;; esac
    for i in $(seq 1 300); do [ ! -f evaluated ] || break; sleep .1; done
    [ -f evaluated ] || exit 42
    echo pytest-end
    touch done
    exit "$TEST_EXIT" ;;
  *"/coach/"*)
    echo eval-output
    touch evaluated
    exit "$EVAL_EXIT" ;;
  *) [ -f done ] || exit 43; echo serial-output ;;
esac
''')
    result, _ = run_shard(tmp_path, runner, files, "1/1", TEST_EXIT=str(test_exit), EVAL_EXIT=str(eval_exit))
    assert result.returncode == int(bool(test_exit or eval_exit))
    log = result.stdout
    assert log.index("pytest-end") < log.index("eval-output") < log.index("serial-output")
    assert ("Failed: pytest (1)" in log) == bool(test_exit)
    assert ("Failed: skills/golem-powers/coach/evals/run_suite.py (1)" in log) == bool(eval_exit)
    assert re.fullmatch(r"skill tests: shard=1/1 files=1 pytest=\d+s evals=\d+s elapsed=\d+s",
                        log.splitlines()[-1])


def test_monitor_evals_overlap_pytest_and_report_failure(tmp_path):
    runner, files, _ = skill_tree(tmp_path, 1, 0)
    folder = Path("skills/golem-powers/collab-monitor/evals")
    (tmp_path / folder).mkdir(parents=True)
    for name in ("owner-exit.py", "state-hygiene.py"):
        (tmp_path / folder / name).touch()
    (tmp_path / "python").write_text(r'''#!/bin/sh
case " $* " in
  *" --collect-only "*) echo "$FILES::test_a" ;;
  *" -m pytest "*)
    for i in $(seq 1 150); do
      if [ -f owner ] && [ -f hygiene ]; then echo pytest-end; exit 0; fi
      sleep .1
    done
    exit 42 ;;
  *"/owner-exit.py "*) echo owner-out; echo owner-error >&2; touch owner; exit 7 ;;
  *"/state-hygiene.py "*) echo hygiene-out; echo hygiene-error >&2; touch hygiene ;;
esac
''')
    result, _ = run_shard(tmp_path, runner, files, "1/1")
    assert result.returncode == 1
    assert "pytest-end" in result.stdout
    assert f"== {folder}/owner-exit.py\nowner-out\nowner-error\n" in result.stdout
    assert f"== {folder}/state-hygiene.py\nhygiene-out\nhygiene-error\n" in result.stdout
    assert f"Failed: {folder}/owner-exit.py (7)" in result.stdout


def test_cancel_after_finished_eval_stops_helpers(tmp_path):
    import fcntl
    import time

    # Each process holds a separate lock until it dies. The helper inherits
    # the first eval's group and the lock, but outlives the eval itself.
    (tmp_path / "first.py").write_text("""
import fcntl, subprocess
with open('helper', 'w') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    subprocess.Popen(['sleep', '30'], pass_fds=(lock.fileno(),), env={'PATH': '/usr/bin:/bin'})
""")
    (tmp_path / "second.py").write_text("""
import fcntl, os, signal, time
with open('second', 'w') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    os.kill(os.getppid(), signal.SIGTERM)
    time.sleep(30)
""")
    result = subprocess.run(
        [sys.executable, str(RUNNER.with_name("run-skill-shard.py")), sys.executable,
         "1/1", "0", "0", "first.py", "second.py"],
        cwd=tmp_path, env=small_env(), timeout=15)
    assert result.returncode == 1
    for name in ("second", "helper"):
        with (tmp_path / name).open() as lock:
            deadline = time.monotonic() + 10
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        pytest.fail(f"{name} still running")
                    time.sleep(.05)


def test_skill_seconds_signal_stops_both_groups(tmp_path):
    import time

    runner, files, _ = skill_tree(tmp_path, 1, 0)
    safe = tmp_path / "skills/golem-powers/coach/evals/run_suite.py"
    safe.parent.mkdir(parents=True)
    safe.touch()
    (tmp_path / "python").write_text(r'''#!/bin/sh
case " $* " in
  *" --collect-only "*) echo "$FILES::test_a"; exit ;;
  *" -m pytest "*" --durations=25 "*) echo $$ > tests.pid ;;
  *" -m pytest "*) exit 41 ;;
  *) echo $$ > eval.pid ;;
esac
exec sleep 45
''')
    pids = [tmp_path / name for name in ("tests.pid", "eval.pid")]
    proc = subprocess.Popen(["bash", str(runner)], cwd=tmp_path,
                            env=small_env(PYTHON_BIN=str(tmp_path / "python"), FILES=files[0],
                                          RUN_SKILL_TESTS_SHARD="1/1"))
    try:
        deadline = time.monotonic() + 30
        while proc.poll() is None and time.monotonic() < deadline:
            if all(path.exists() and path.read_text().strip() for path in pids):
                break
            time.sleep(.05)
        assert all(path.exists() for path in pids)
        proc.terminate()
        assert proc.wait(timeout=15) == 1
        for path in pids:
            with pytest.raises(ProcessLookupError):
                os.kill(int(path.read_text()), 0)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=15)


@pytest.mark.parametrize("settings", [{}, {"RUN_SKILL_TESTS_PR": "true"}])
def test_shard_setting_never_reaches_pytest_or_eval_children(tmp_path, settings):
    runner, files, _ = skill_tree(tmp_path, 4, 2)
    for shard in ("1/2", "2/2", ""):
        result, lines = run_shard(tmp_path, runner, files, shard, **settings)
        assert result.returncode == 0, result.stderr
        seen = (tmp_path / f"calls-{shard.replace('/', '-')}.env").read_text().splitlines()
        assert seen and set(seen) == {"unset"}, (shard, seen)


def test_skill_shard_without_env_runs_the_whole_list(tmp_path):
    runner, files, _ = skill_tree(tmp_path, 3, 1)
    result, lines = run_shard(tmp_path, runner, files, "")
    assert result.returncode == 0, result.stderr
    assert lines[0] == "-m pytest skills/golem-powers/example/tests -q -n 4 --durations=25 --durations-min=3"


@pytest.mark.parametrize("bad", ["0/3", "4/3", "3/0", "1", "x/3", "1/3/1", "01/3"])
def test_wrong_skill_shard_is_refused(tmp_path, bad):
    runner, files, _ = skill_tree(tmp_path, 3, 1)
    result, lines = run_shard(tmp_path, runner, files, bad)
    assert result.returncode == 2, result.stdout
    assert "must be K/N" in result.stderr
    assert lines == []


def test_skill_shard_with_nothing_to_run_is_refused(tmp_path):
    runner, files, _ = skill_tree(tmp_path, 1, 1)
    result, lines = run_shard(tmp_path, runner, files, "3/3")
    assert result.returncode == 2
    assert "has no test files" in result.stderr
    assert lines == []


def test_skill_shard_fails_when_collection_fails(tmp_path):
    runner, files, _ = skill_tree(tmp_path, 3, 1)
    result, lines = run_shard(tmp_path, runner, files, "1/2", COLLECT_FAIL="1")
    assert result.returncode == 1
    assert "pytest collection failed" in result.stderr
    assert lines == []


# --- workflow wiring ------------------------------------------------------------------

def workflow(path=WORKFLOW):
    # The repo's vendored workflow parser, through node: no PyYAML in the ratchet's Python.
    script = ("import(process.argv[1]).then(m => process.stdout.write(JSON.stringify("
              "m.parseDocument(require('fs').readFileSync(process.argv[2], 'utf8'), "
              "{ uniqueKeys: true }).toJS())))")
    parser = ROOT / "scripts" / "lib" / "vendor" / "actions-yaml.generated.mjs"
    result = subprocess.run(["node", "-e", script, parser.as_uri(), str(path)], env=small_env(),
                            text=True, capture_output=True, check=True)
    return json.loads(result.stdout)


@pytest.mark.parametrize("failure", ["list", "live"])
def test_cancel_api_failure_warns_without_post(failure):
    step, = workflow()["jobs"]["cancel-superseded"]["steps"]
    fake = r'''
    gh() {
      case "$*" in
        "api --paginate "*)
          echo '{"workflow_runs":[{"id":1,"event":"pull_request","run_number":1,"head_sha":"A","pull_requests":[{"number":7}]}]}'
          [[ "$FAILURE" != list ]] ;;
        "api repos/r/pulls/7 --jq .head.sha") echo B; [[ "$FAILURE" != live ]] ;;
        "api -X POST "*) echo "$*" ;;
        *) exit 2 ;;
      esac
    }
    '''
    result = subprocess.run(["bash", "-eo", "pipefail", "-c", fake + step["run"]],
                            env=small_env(PR="7", HEAD_SHA="B", GITHUB_REPOSITORY="r",
                                          GITHUB_RUN_NUMBER="3", FAILURE=failure),
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("::warning::")
    assert "POST" not in result.stdout


def test_only_new_pr_heads_cancel_superseded_runs():
    document = workflow()
    assert "concurrency" not in document
    job = document["jobs"]["cancel-superseded"]
    assert job["if"] == ("github.event_name == 'pull_request' && github.event.action == 'synchronize' "
                         "&& github.event.pull_request.head.repo.full_name == github.repository")
    step, = job["steps"]
    assert step["env"]["PR"] == "${{ github.event.number }}"
    assert step["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"
    # Only this workflow's active PR runs enter the group, never either master
    # push, a schedule or a manual run. A ready event on B also stays alive.
    fake = r'''
    gh() {
      case "$*" in
        "api --paginate repos/r/actions/workflows/golem-powers-skill-tests.yml/runs?event=pull_request&status=in_progress&per_page=100") echo "$RUNS" ;;
        "api --paginate repos/r/actions/workflows/golem-powers-skill-tests.yml/runs?event=pull_request&status=queued&per_page=100") echo '{"workflow_runs":[]}' ;;
        "api repos/r/pulls/7 --jq .head.sha") echo "$LIVE" ;;
        "api -X POST repos/r/actions/runs/"*) echo "$*" ;;
        *) exit 2 ;;
      esac
    }
    '''
    runs = [dict(id=i, run_number=i, head_sha=head, pull_requests=[{"number": pr}], event="pull_request")
            for i, (pr, head) in enumerate([(7, "A"), (8, "A"), (7, "B"), (7, "B"), (7, "C")])]
    runs.extend(dict(runs[0], id=i, event=event)
                for i, event in enumerate(["push", "push", "schedule", "workflow_dispatch"], 5))
    for live, expected in [("B", "api -X POST repos/r/actions/runs/0/cancel"), ("C", "")]:
        result = subprocess.run(["bash", "-eo", "pipefail", "-c", fake + step["run"]],
                                env=small_env(PR="7", HEAD_SHA="B", LIVE=live, GITHUB_REPOSITORY="r",
                                              GITHUB_RUN_NUMBER="3", RUNS=json.dumps({"workflow_runs": runs})),
                                text=True, capture_output=True, check=True)
        assert result.stdout.strip() == expected


def image_errors(job):
    available = set(job.get("env", {})) & {"ImageOS", "ImageVersion"}
    writer = 'echo "APT_IMAGE=$ImageOS-$ImageVersion" >> "$GITHUB_ENV"'
    metadata = {k: v for k, v in job.items() if k != "steps"}
    for index, step in enumerate([metadata, *job.get("steps", [])]):
        key = step.get("with", {}).get("key", "")
        where = f"step {index} {step.get('name', key)}"
        required = set(re.findall(r"\benv\.(ImageOS|ImageVersion|APT_IMAGE)\b", json.dumps(step)))
        if "-apt-" in key and not re.search(r"\$\{\{\s*env\.APT_IMAGE\s*\}\}-apt-", key):
            yield f"{where}: missing runner image"
        elif required - available:
            yield f"{where}: {', '.join(sorted(required - available))} unavailable"
        if "if" not in step:
            for line in step.get("run", "").splitlines():
                if line.strip() == writer:
                    available.add("APT_IMAGE")
                for name in ("ImageOS", "ImageVersion"):
                    if line.strip() == f'echo "{name}=${name}" >> "$GITHUB_ENV"':
                        available.add(name)


def test_workflow_cache_image_is_written_before_use():
    errors = []
    for path in sorted(WORKFLOW.parent.iterdir()):
        if path.suffix in {".yml", ".yaml"}:
            document = workflow(path)
            jobs = document.pop("jobs")
            errors.extend(f"{path.name} {error}" for error in image_errors(document))
            for ident, job in jobs.items():
                errors.extend(f"{path.name}/{ident} {error}" for error in image_errors(job))
    assert not errors, "\n".join(errors)


def test_cache_rejects_late_image_writer():
    cache = {"with": {"key": "${{ env.APT_IMAGE }}-apt-tools-v1"}}
    writer = {"run": 'echo "APT_IMAGE=$ImageOS-$ImageVersion" >> "$GITHUB_ENV"'}
    assert not list(image_errors({"steps": [writer, cache]}))
    assert list(image_errors({"steps": [cache, writer]})) == [
        "step 1 ${{ env.APT_IMAGE }}-apt-tools-v1: APT_IMAGE unavailable"]


def test_python_script_cache_matches_skill_downloads():
    jobs = workflow()["jobs"]
    def pair(job):
        steps = jobs[job]["steps"]
        index, = [i for i, step in enumerate(steps)
                  if step.get("run", "").endswith("apt-install.sh zsh jq lsof ffmpeg ripgrep")]
        return steps[index - 1], steps[index]

    cache, install = pair("script-tests")
    reference, _ = pair("python-skill-tests")
    assert cache["if"] == install["if"] == "matrix.part == 'python-1' || matrix.part == 'python-2'"
    assert cache["uses"] == reference["uses"]
    assert cache["with"] == reference["with"]
    assert cache["with"]["path"] == "${{ runner.temp }}/apt-archives/*.deb"


def python_units(part):
    return json.loads((ROOT / f"scripts/ci/python-suites-{part}.json").read_text())["units"]


def test_python_lane_private_directories_can_overlap():
    pool = {u["name"] for part in (1, 2) for u in python_units(part) if not (u.get("quiet") or u.get("alone"))}
    assert {
        "workspace-lease", "workspace-retire", "workspace-preservation", "agent-browser",
        "codex-hooks-native", "workspace-generation", "cmuxlayer-off", "installed-skill-parity",
        "pr-watch", "writer-locks", "stalker-admission", "stalker-runtime-context",
    } <= pool


def test_python_lane_quiet_limits():
    first, second = [json.loads((ROOT / f"scripts/ci/python-suites-{part}.json").read_text())
                     for part in (1, 2)]
    assert "quietLanes" not in first and second["quietLanes"] == 3
    assert [u["name"] for u in second["units"] if u.get("pairOnly")] == ["scheduled-task-gates"]


def test_python_lane_deadlines_stay_quiet():
    quiet = {u["name"] for part in (1, 2) for u in python_units(part) if u.get("quiet")}
    assert quiet == {"heavy-records", "guard-refusal-ledgers", "codex-policy-hook",
                     "block-dangerous-commands", "guarded-remove", "heavy-suite-lock", "heavy-suite-setuid",
                     "heavy-suite-timeout", "heavy-survivors", "merge-gate", "merge-gate-history", "scheduled-task-gates"}


def test_python_lane_balance():
    first = {u["name"]: u for u in python_units(1)}
    second = {u["name"]: u for u in python_units(2)}
    # The request uses an ephemeral port and checks only its own process tree.
    assert not (second["deepsource-issues"].get("quiet") or second["deepsource-issues"].get("alone"))
    assert first["guard-refusal-ledgers"]["quiet"] and "disk-keeper" in second
    assert first["codex-policy-hook"]["seconds"] > first["heavy-suite-timeout"]["seconds"]
    assert second["heavy-survivors"]["seconds"] > second["merge-gate-history"]["seconds"]
    # The scratch suite must start in the first quiet wave. Starting it
    # after history left over two minutes on the last worker.
    quiet = [u for u in second.values() if u.get("quiet") and not u.get("pairOnly")]
    first_wave = sorted(quiet, key=lambda u: -u["seconds"])[:3]
    assert "guarded-remove" in [u["name"] for u in first_wave]
    assert first["heavy-suite-timeout"]["quiet"]
    assert not (first["codex-policy-parity"].get("quiet") or first["codex-policy-parity"].get("alone"))


def test_python_lane_coverage():
    rows = json.loads(INVENTORY.read_text())["python_units"]
    actual = command_inventory(workflow())
    for part, expected in enumerate(rows, 1):
        assert actual[f"script-tests/python_{part}"] == [
            f"node scripts/ci/run-lanes.mjs scripts/ci/python-suites-{part}.json"]
        commands = [u["command"] for u in python_units(part)]
        assert commands == [line.split() for line in expected]
        for args in commands:
            path = ("scripts/tests/" + args[-1] if "unittest" in args
                    else next(arg for arg in args if arg.endswith(".py")))
            assert (ROOT / path).is_file(), path


@pytest.mark.parametrize("failure", ["none", "sync", "writer", "sync39", "all",
                                     "interrupt-sync", "interrupt-writer", "interrupt-sync39"])
def test_offline_suites_join_and_report_each_exit(tmp_path, failure):
    # Use the production commands and substitute only the interpreters.
    units = [u for u in python_units(1) if "unittest" in u["command"]]
    assert len(units) == 3
    for binary in ("python", "python3.9"):
        fake = tmp_path / binary
        fake.write_text("""#!/bin/sh
case "$0 $*" in
  *python3.9*) suite=sync39 ;;
  *real_writer*) suite=writer ;;
  *) suite=sync ;;
esac
echo "<$suite> output" >&2
if [ "$FAILURE" = "interrupt-$suite" ]; then
  kill -TERM "$PPID"
  sleep 30
fi
if [ "$FAILURE" = "$suite" ] || [ "$FAILURE" = all ]; then exit 17; fi
exit 0
""")
        fake.chmod(0o755)
    manifest = tmp_path / "offline.json"
    manifest.write_text(json.dumps(dict(timeoutSeconds=45, ownHome=False, units=units)))
    result = subprocess.run([real_node(), "scripts/ci/run-lanes.mjs", str(manifest)], cwd=ROOT,
                            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60,
                            env=small_env(PATH=f"{tmp_path}:{os.environ['PATH']}", FAILURE=failure,
                                          HOME=str(tmp_path), TMPDIR=str(tmp_path)))
    assert result.returncode == int(failure != "none"), result.stdout
    for name in ("sync", "writer", "sync39"):
        if not failure.startswith("interrupt-") or failure == f"interrupt-{name}":
            assert f"<{name}> output" in result.stdout
    if not failure.startswith("interrupt-"):
        for name, unit in zip(("sync", "sync39", "writer"), units):
            assert (f"FAIL {unit['name']}: exit 17," in result.stdout) == (failure in (name, "all"))


def test_required_check_names_are_closing_jobs_over_all_parts():
    jobs = workflow()["jobs"]
    by_name = {job.get("name"): (ident, job) for ident, job in jobs.items()}
    ident, job = by_name["Python skill test suites"]
    assert set(job["needs"]) == {"python-skill-tests", "mutant-inputs", "mutants"}
    assert job["if"] == f"always() && ({DRAFT_GATE})"
    assert job["steps"][-1]["run"] == " ".join(("python3 scripts/ci/parts-green.py", *PY_ARGS))
    ident, job = by_name["Script test suites (bun, node, sh)"]
    assert job["needs"] == ["script-tests"]
    assert job["if"] == f"always() && ({DRAFT_GATE})"
    assert job["steps"][-1]["run"] == ("python3 scripts/ci/parts-green.py "
                                       "script-tests=node,bun,python_1,python_2")
    for closer in ("Python skill test suites", "Script test suites (bun, node, sh)"):
        assert by_name[closer][1]["steps"][-1]["env"]["NEEDS"] == "${{ toJSON(needs) }}"


def test_every_matrix_row_reports_its_own_output_as_its_last_step():
    # GitHub combines job outputs across matrix rows when their names differ.
    jobs = workflow()["jobs"]
    expected = {"script-tests": ["python_1", "python_2", "bun", "node"],
                "python-skill-tests": list(SKILL_ROWS), "mutants": list(SHARD_ROWS)}
    for ident, rows in expected.items():
        job = jobs[ident]
        assert [row["row"] for row in job["strategy"]["matrix"]["include"]] == rows, ident
        assert job["outputs"] == {row: f"${{{{ steps.done.outputs.{row} }}}}" for row in rows}, ident
        last = job["steps"][-1]
        assert last == {"name": "Row done", "id": "done", "env": {"ROW": "${{ matrix.row }}"},
                        "run": 'echo "$ROW=success" >> "$GITHUB_OUTPUT"'}, ident
    assert sorted(j for j, job in jobs.items() if "strategy" in job) == sorted(expected)


def test_every_job_has_a_timeout_and_parts_keep_the_draft_gate():
    jobs = workflow()["jobs"]
    for ident, job in jobs.items():
        assert isinstance(job.get("timeout-minutes"), int) and job["timeout-minutes"] > 0, ident
    for ident in ("script-tests", "python-skill-tests", "mutant-inputs", "shell-skill-tests"):
        assert jobs[ident]["if"] == DRAFT_GATE, ident


def test_mutant_shards_run_only_on_the_explicit_decision():
    jobs = workflow()["jobs"]
    mutants = jobs["mutants"]
    assert mutants["needs"] == ["mutant-inputs"]
    assert mutants["if"] == "needs.mutant-inputs.outputs.needed == 'true'"
    assert mutants["strategy"]["fail-fast"] is False
    shards = [row["shard"] for row in mutants["strategy"]["matrix"]["include"]]
    assert shards == list(range(1, len(shards) + 1))
    run = mutants["steps"][-2]["run"]
    assert run == ('python scripts/ci/pristine-harness.py mutation-proof '
                   '--shard "${{ matrix.shard }}/${{ strategy.job-total }}"')
    decide = jobs["mutant-inputs"]["steps"][-1]
    assert decide["env"]["NEEDED"] == (
        "${{ github.event_name == 'workflow_dispatch' || (github.event_name == 'schedule' && "
        "github.ref == 'refs/heads/master') || (github.event_name == 'pull_request' && "
        "steps.mutant-paths.outputs.relevant == 'true') }}")
    assert jobs["mutant-inputs"]["outputs"]["needed"] == "${{ steps.decide.outputs.needed }}"


@pytest.mark.parametrize("event,relevant,needed,code,output", [
    ("pull_request", "true", "true", 0, "needed=true"),
    ("pull_request", "false", "false", 0, "needed=false"),
    ("pull_request", "", "false", 1, ""),
    ("pull_request", "maybe", "false", 1, ""),
    ("schedule", "", "true", 0, "needed=true"),
    ("push", "", "false", 0, "needed=false"),
])
def test_mutant_decision_step(tmp_path, event, relevant, needed, code, output):
    step = workflow()["jobs"]["mutant-inputs"]["steps"][-1]
    out = tmp_path / "out"
    out.write_text("")
    result = subprocess.run(["bash", "-e", "-c", step["run"]], text=True, capture_output=True,
                            env=small_env(EVENT=event, RELEVANT=relevant, NEEDED=needed,
                                          GITHUB_OUTPUT=str(out)))
    assert result.returncode == code, result.stderr
    assert out.read_text().strip() == output


def test_skill_shards_in_the_matrix_are_complete():
    job = workflow()["jobs"]["python-skill-tests"]
    shards = [row["shard"] for row in job["strategy"]["matrix"]["include"] if row["part"] == "skills"]
    total = len(shards)
    assert shards == [f"{i}/{total}" for i in range(1, total + 1)]
    assert job["strategy"]["fail-fast"] is False
    step = next(s for s in job["steps"] if s.get("run") == "scripts/ci/run-skill-tests.sh")
    assert step["if"] == "matrix.part == 'skills'"
    assert step["env"] == {"RUN_SKILL_TESTS_SHARD": "${{ matrix.shard }}",
                           "RUN_SKILL_TESTS_PR": "${{ github.event_name == 'pull_request' }}"}


def test_every_step_of_a_part_job_runs_in_some_part():
    jobs = workflow()["jobs"]
    for ident, key in (("script-tests", "part"), ("python-skill-tests", "part")):
        matrix = jobs[ident]["strategy"]["matrix"]
        parts = set(matrix.get(key) or [row[key] for row in matrix["include"]])
        for step in jobs[ident]["steps"]:
            condition = step.get("if")
            if condition is None:
                continue
            assert condition.startswith("matrix.part == '"), (ident, step.get("name"))
            assert condition.split("'")[1] in parts, (ident, step.get("name"))


# --- command inventory ------------------------------------------------------------------
# Every test command of the workflow, written down per job and matrix row in
# fixtures/ci-split/command-inventory.json, with the overlaps master already had.

INVENTORY = ROOT / "scripts" / "tests" / "fixtures" / "ci-split" / "command-inventory.json"
TEST_COMMAND = re.compile(
    r"^(python3?(\.\d+)? (-B )?-m (pytest|unittest)|python3? scripts/|bun (--no-install )?test |"
    r"bun run test$|node --test |node scripts/ci/|bash (scripts|skills)/\S+\.test\.sh|"
    r"scripts/ci/run-skill-tests\.sh$)")
EXPRESSION = re.compile(r"\$\{\{\s*(matrix\.[a-z_-]+|strategy\.job-total)\s*\}\}")


def command_inventory(document):
    """{"job" or "job/row": [test command, ...]} for every job and matrix row, in step order."""
    found = {}
    for ident, job in document["jobs"].items():
        matrix = (job.get("strategy") or {}).get("matrix")
        rows = matrix["include"] if matrix else [None]
        for row in rows:
            def render(text):
                return EXPRESSION.sub(lambda m: str(len(rows)) if m.group(1) == "strategy.job-total"
                                      else str(row[m.group(1)[len("matrix."):]]), text)
            key = f"{ident}/{row['row']}" if row else ident
            if key in found:
                raise AssertionError(f"duplicate matrix row {key}")
            commands = []
            for step in job.get("steps", []):
                condition, prefix = step.get("if"), ""
                match = re.fullmatch(r"matrix\.part == '([^']+)'", condition or "")
                if match and (not row or row.get("part") != match.group(1)):
                    continue
                if condition is not None and not match:
                    prefix = f"[if {condition}] "
                prefix += "".join(f"{name}={render(value)} " for name, value in sorted((step.get("env") or {}).items())
                                 if name in ("RUN_SKILL_TESTS_SHARD", "RUN_SKILL_TESTS_PR"))
                text = render(step.get("run") or "").replace("\\\n", " ")
                for line in text.splitlines():
                    line = " ".join(line.split())
                    if TEST_COMMAND.match(line):
                        commands.append(prefix + line)
            found[key] = commands
    return found


def node_units():
    return json.loads((ROOT / "scripts/ci/node-suites.json").read_text())["units"]


def bun_units():
    return json.loads((ROOT / "scripts/ci/bun-suites.json").read_text())["units"]


INSTALLER = "./scripts/tests/install-hooks.test.mjs"


def installer_commands():
    return [u["command"] for u in bun_units() if INSTALLER in u["command"]]


@pytest.mark.skipif(not shutil.which("bun"), reason="requires Bun for test discovery")
def test_installer_parts_cover_each_registration_once(tmp_path):
    import xml.etree.ElementTree as ET

    def names(command, label):
        # A nonmatching filter records every registration as skipped in JUnit.
        report = tmp_path / f"{label}.xml"
        result = subprocess.run([*command, "-t", "^$", "--reporter=junit", f"--reporter-outfile={report}"],
                                cwd=ROOT, env=small_env(), capture_output=True, text=True, timeout=30)
        assert report.exists(), result.stderr
        cases = ET.parse(report).findall(".//testcase")
        assert cases and all(case.find("skipped") is not None for case in cases), result.stderr
        return [case.attrib["name"] for case in cases]

    full = names(["bun", "test", INSTALLER], "full")
    parts = [names(command, i) for i, command in enumerate(installer_commands())]
    assert parts == [full[::2], full[1::2]]


@pytest.mark.skipif(not shutil.which("bun"), reason="requires Bun for test discovery")
@pytest.mark.parametrize("bad", ["3/2", "0/2", "text", ""])
def test_installer_rejects_invalid_part(bad):
    result = subprocess.run(["bun", "test", INSTALLER, "-t", "^$"], cwd=ROOT,
                            env=small_env(INSTALL_HOOKS_PART=bad), capture_output=True, text=True, timeout=30)
    assert result.returncode != 0 and "Invalid INSTALL_HOOKS_PART" in result.stderr


def bun_test_files(folder):
    return {path for path in folder.iterdir()
            if re.search(r"[._](test|spec)\.([cm]?[jt]s|[jt]sx)$", path.name) and path.is_file()}


def test_bun_inventory_detects_unlisted_specs(tmp_path):
    names = {"example.spec.ts", "view.spec.jsx", "module_spec.cts", "view_test.tsx"}
    for name in names | {"helper.ts", "example.spec.py", "example-spec.ts", "example.spec.mtsx"}:
        (tmp_path / name).write_text('import {test} from "bun:test"; test("example", () => {});')
    assert {path.name for path in bun_test_files(tmp_path)} == names


def test_bun_coverage_reports_unlisted_spec(tmp_path):
    tests = tmp_path / "scripts/tests"
    tests.mkdir(parents=True)
    (tmp_path / "scripts/cc").mkdir()
    for name in ("example.spec.ts", "listed.test.mjs", "other.spec.ts"):
        (tests / name).touch()
    actual = {"other": ["bun test ./scripts/tests/other.spec.ts"]}
    assert unlisted_bun_tests(tmp_path, actual, ["./scripts/tests/listed.test.mjs"]) == [
        "scripts/tests/example.spec.ts"]


def node_row_commands(units):
    # The original Node row also ran standalone Bun tests with --no-env-file.
    return [u["command"] for u in units if u["command"][0] == "node" or "--no-env-file" in u["command"]]


def test_bun_lane_coverage():
    expected = json.loads(INVENTORY.read_text())
    actual = command_inventory(workflow())
    assert actual["script-tests/bun"] == ["node scripts/ci/run-lanes.mjs scripts/ci/bun-suites.json"]
    assert "node scripts/ci/run-lanes.mjs scripts/ci/node-suites.json" in actual["script-tests/node"]
    units = bun_units() + node_units()
    push, = [unit["command"] for unit in units if unit["name"] == "ratchet-push"]
    assert "./scripts/tests/ratchet-post-merge-m4-release.test.mjs" in push
    standalone = node_row_commands(node_units())
    commands = [u["command"] for u in units if u["command"] not in standalone]
    original = [line.split() for line in expected["bun_units"]]
    # Count the installer as one file only after checking both exact commands.
    installer = ["bun", "test", INSTALLER]
    assert installer_commands() == [["env", f"INSTALL_HOOKS_PART={n}/2", *installer] for n in (1, 2)]
    commands = [cmd for cmd in commands if INSTALLER not in cmd] + [installer]
    # The first and last calls may split. All previously separate calls keep their flags.
    for command in original[1:-1]:
        assert command in commands
    for path in original[0][2:]:
        assert ["bun", "test", path] in commands
    paths = []
    for command in commands:
        if command[:2] != ["bun", "test"]:
            assert command in original[1:-1]
        args = command[command.index("test") + 1:]
        assert args and all(arg.startswith("./") and (ROOT / arg).exists() for arg in args)
        paths.extend(args)
    assert len(paths) == len(set(paths))
    assert sorted(paths) == sorted(arg for cmd in original for arg in cmd if arg.startswith("./"))

    # Freeze the existing exceptions, including tests run by other workflows.
    paths.extend(arg for command in standalone for arg in command)
    assert unlisted_bun_tests(ROOT, actual, paths) == expected["scripts_outside_inventory"]


def check_node_commands(units):
    expected = json.loads(INVENTORY.read_text())["node_units"]
    fleet = " ".join(sorted(str(p.relative_to(ROOT)) for p in (ROOT / "scripts/fleet").glob("*.test.mjs")))
    commands = [" ".join(command) for command in node_row_commands(units)]
    assert sorted(commands) == sorted(line.replace("scripts/fleet/*.test.mjs", fleet) for line in expected)


def test_node_lane_coverage():
    check_node_commands(node_units())


def test_node_lane_rejects_missing_file():
    units = node_units()
    with pytest.raises(AssertionError):
        check_node_commands([u for u in units if "scripts/tests/prune-runs.test.mjs" not in u["command"]])


def unlisted_bun_tests(root, actual, paths):
    listed = {arg.removeprefix("./") for row in actual.values() for cmd in row for arg in cmd.split()}
    listed.update(path.removeprefix("./") for path in paths)
    discovered = {str(path.relative_to(root)) for folder in ("scripts/tests", "scripts/cc")
                  for path in bun_test_files(root / folder)}
    return sorted(discovered - listed)


def file_overlaps(inventory):
    """Test files run by more than one command, and named Python files run-skill-tests also collects."""
    counts = {}
    lanes = [" ".join(u["command"]) for part in (1, 2) for u in python_units(part)]
    lanes.extend(" ".join(u["command"]) for u in bun_units() + node_units())
    for commands in [*inventory.values(), lanes]:
        for command in commands:
            for token in command.split():
                path = token.removeprefix("./")
                if re.fullmatch(r"(scripts|skills|launchd|packages)/(\S+/)?(test_[^/]+\.py|[^/]+\.test\.(mjs|ts|sh))", path):
                    counts[path] = counts.get(path, 0) + 1
    repeated = sorted(path for path, count in counts.items() if count > 1)
    collected = sorted(path for path in counts
                       if re.fullmatch(r"scripts/tests/(test_[^/]*|[^/]*_test)\.py", path))
    return {"run_by_more_than_one_command": repeated, "named_and_collected_by_run_skill_tests": collected}


@pytest.mark.parametrize("pr", ["true", "false"])
def test_only_pr_shards_leave_eight_files_to_the_script_jobs(tmp_path, pr):
    dedicated = json.loads(INVENTORY.read_text())["pr_script_only"]
    assert len(set(dedicated)) == len(dedicated) == 8
    commands = [" ".join(u["command"]) for part in (1, 2) for u in python_units(part)]
    for path in dedicated:
        assert commands.count(f"python -m pytest {path} -q") == 1, path

    runner, files, _ = pr_tree(tmp_path, 6, 5)
    evals = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.glob("skills/*/*/evals/run_suite.py"))
    files += sorted(str(p.relative_to(ROOT)) for p in (ROOT / "scripts/tests").glob("test_*.py"))
    assert set(dedicated) <= set(files)
    owned = {p for command in commands if command.startswith("python -m pytest ")
             for p in command.split() if p.endswith(".py")}
    assert set(dedicated) <= owned
    seen, seen_evals = [], []
    for index in range(3):
        result, lines = run_shard(tmp_path, runner, files, f"{index + 1}/3", RUN_SKILL_TESTS_PR=pr,
                                  GITHUB_ACTIONS="true", GITHUB_EVENT_NAME="pull_request")
        assert result.returncode == 0, result.stderr
        expected = files[index::3] if pr == "false" else lines[0].split()[2:-6]
        seen.extend(expected)
        assert lines[0] == f"-m pytest {' '.join(expected)} -q -n 4 --dist=worksteal --durations=25 --durations-min=3"
        if pr == "false":
            assert lines[1:] == evals[index::3]
        seen_evals.extend(lines[1:])
    assert sorted(seen_evals) == evals
    assert sorted(seen) == sorted(set(files) - (owned if pr == "true" else set()))


def test_command_inventory_matches_the_written_down_list():
    expected = json.loads(INVENTORY.read_text())
    actual = command_inventory(workflow())
    assert list(actual) == list(expected["rows"])
    for key, commands in expected["rows"].items():
        assert actual[key] == commands, key
    assert file_overlaps(actual) == expected["overlaps"]


def mutated(edit):
    document = copy.deepcopy(workflow())
    edit(document["jobs"])
    return document


def drop_bun(jobs):
    jobs["script-tests"]["strategy"]["matrix"]["include"] = [
        row for row in jobs["script-tests"]["strategy"]["matrix"]["include"] if row["part"] != "bun"]
    jobs["script-tests"]["steps"] = [s for s in jobs["script-tests"]["steps"] if s.get("name") != "bun suites"]


def drop_skill_shard(jobs):
    jobs["python-skill-tests"]["strategy"]["matrix"]["include"].pop(1)


def drop_mutant_shard(jobs):
    jobs["mutants"]["strategy"]["matrix"]["include"].pop()


def duplicate_step(jobs):
    steps = jobs["script-tests"]["steps"]
    index = next(i for i, s in enumerate(steps) if s.get("name") == "node suites")
    steps.insert(index, copy.deepcopy(steps[index]))


def duplicate_row(jobs):
    rows = jobs["python-skill-tests"]["strategy"]["matrix"]["include"]
    rows.append(copy.deepcopy(rows[0]))


def move_step(jobs):
    step = next(s for s in jobs["script-tests"]["steps"] if s.get("name") == "shell suites")
    step["if"] = "matrix.part == 'bun'"


def drop_command(jobs):
    step = next(s for s in jobs["script-tests"]["steps"] if s.get("name") == "node suites")
    step["run"] = ""


@pytest.mark.parametrize("edit", [drop_bun, drop_skill_shard, drop_mutant_shard, duplicate_step,
                                  duplicate_row, move_step, drop_command])
def test_command_inventory_catches_a_deleted_duplicated_or_moved_step_or_row(edit):
    expected = json.loads(INVENTORY.read_text())
    try:
        actual = command_inventory(mutated(edit))
    except AssertionError:
        return
    assert (actual != expected["rows"] or list(actual) != list(expected["rows"])
            or file_overlaps(actual) != expected["overlaps"])
