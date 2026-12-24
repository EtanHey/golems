"""The skill-test workflow runs its parts side by side and closes them with one rule.

Covers the closing rule (scripts/ci/parts-green.py), the mutant shards
(pristine-harness.py --shard) and the skill-suite shards (run-skill-tests.sh).
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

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


PY_ARGS = ("python-skill-tests", "mutant-inputs", "mutants", "--not-needed", "mutants:mutant-inputs")


def py_needs(parts="success", inputs="success", needed="true", mutants="success"):
    return {
        "python-skill-tests": {"result": parts, "outputs": {}},
        "mutant-inputs": {"result": inputs, "outputs": {"needed": needed} if needed is not None else {}},
        "mutants": {"result": mutants, "outputs": {}},
    }


# --- closing rule -------------------------------------------------------------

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
    assert closing(py_needs(needed="false", mutants="skipped"),
                   "python-skill-tests", "mutant-inputs", "mutants").returncode == 1


def test_closing_rule_refuses_bad_arguments():
    for args, message in (((), "name every part"),
                          (("mutants", "--not-needed", "mutants"), "PART:DETECTOR"),
                          (("mutants", "--not-needed", "other:mutant-inputs"), "name every part"),
                          (("mutants", "--not-needed", "mutants:mutant-inputs"), "name every part")):
        result = closing(py_needs(), *args)
        assert result.returncode == 2 and message in result.stderr, (args, result.stderr)


# --- mutant shards --------------------------------------------------------------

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
        assert len(pytest_calls) == 1 and pytest_calls[0].endswith(" -q -n 4")
        seen_files.extend(pytest_calls[0].split()[2:-3])
        seen_evals.extend(l for l in lines if not l.startswith("-m pytest"))
    assert sorted(seen_files) == files and len(seen_files) == len(set(seen_files))
    assert sorted(seen_evals) == evals and len(seen_evals) == len(set(seen_evals))


def test_skill_shard_without_env_runs_the_whole_list(tmp_path):
    runner, files, _ = skill_tree(tmp_path, 3, 1)
    result, lines = run_shard(tmp_path, runner, files, "")
    assert result.returncode == 0, result.stderr
    assert lines[0] == "-m pytest skills/golem-powers/example/tests -q -n 4"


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

def workflow():
    return yaml.safe_load(WORKFLOW.read_text())


def test_required_check_names_are_closing_jobs_over_all_parts():
    jobs = workflow()["jobs"]
    by_name = {job.get("name"): (ident, job) for ident, job in jobs.items()}
    ident, job = by_name["Python skill test suites"]
    assert set(job["needs"]) == {"python-skill-tests", "mutant-inputs", "mutants"}
    assert job["if"] == f"always() && ({DRAFT_GATE})"
    assert job["steps"][-1]["run"] == ("python3 scripts/ci/parts-green.py python-skill-tests "
                                       "mutant-inputs mutants --not-needed mutants:mutant-inputs")
    ident, job = by_name["Script test suites (bun, node, sh)"]
    assert job["needs"] == ["script-tests"]
    assert job["if"] == f"always() && ({DRAFT_GATE})"
    assert job["steps"][-1]["run"] == "python3 scripts/ci/parts-green.py script-tests"
    for closer in ("Python skill test suites", "Script test suites (bun, node, sh)"):
        assert by_name[closer][1]["steps"][-1]["env"]["NEEDS"] == "${{ toJSON(needs) }}"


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
    assert mutants["strategy"]["matrix"]["shard"] == list(range(1, len(mutants["strategy"]["matrix"]["shard"]) + 1))
    run = mutants["steps"][-1]["run"]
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
    assert step["env"] == {"RUN_SKILL_TESTS_SHARD": "${{ matrix.shard }}"}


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
