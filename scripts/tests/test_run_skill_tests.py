from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "scripts" / "ci" / "run-skill-tests.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "golem-powers-skill-tests.yml"
REQUIREMENTS = ROOT / "scripts" / "skill-test-requirements.txt"


def test_runner_lists_python_skill_test_suites_only():
    env = {**os.environ, "RUN_SKILL_TESTS_LIST_ONLY": "1"}
    result = subprocess.run(
        [str(RUNNER)],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    suites = set(result.stdout.splitlines())

    assert "skills/golem-powers/install-runbook-linter/tests" in suites
    assert "skills/golem-powers/tdd-guard/hooks/tests" not in suites
    assert "skills/golem-powers/frustration-capture/hooks/tests" in suites
    assert "skills/golem-powers/eas-prebuild-check/tests" not in suites


def test_runner_collects_python_dunder_tests_dirs_and_scripts_tests():
    env = {**os.environ, "RUN_SKILL_TESTS_LIST_ONLY": "1"}
    result = subprocess.run(
        [str(RUNNER)],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    suites = set(result.stdout.splitlines())

    assert "skills/golem-powers/weave/scripts/__tests__" in suites
    assert "skills/golem-powers/cursor-workflows/__tests__" in suites
    assert "skills/golem-powers/convention-audit/scripts/__tests__" in suites
    assert "scripts/tests" in suites
    # Shell-only __tests__ dirs are not pytest suites.
    assert "skills/golem-powers/_shared/research/__tests__" not in suites
    assert not any("/_archive/" in suite for suite in suites)


def test_touched_listing_visits_only_requested_skills(tmp_path):
    trace = tmp_path / "calls"
    shim = tmp_path / "find"
    shim.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >> "$TRACE"\nexec "$FIND" "$@"\n')
    shim.chmod(0o755)
    env = {"PATH": f"{tmp_path}:{os.defpath}", "TRACE": str(trace),
           "FIND": shutil.which("find"), "RUN_SKILL_TESTS_LIST_ONLY": "1"}

    def listed(*names):
        return subprocess.run([str(RUNNER), *names], env=env, capture_output=True, text=True,
                              check=True).stdout.splitlines()

    names = ("weave", "collab-monitor", "false-green-gate")
    expected = [p for p in listed() if p.startswith(tuple(f"skills/golem-powers/{s}/" for s in names))]
    trace.write_text("")
    assert expected and listed(*names, "_archive", "missing-skill") == expected
    assert "skills/golem-powers" not in trace.read_text().splitlines()
    assert "frustration-capture" not in trace.read_text()
    assert listed("_archive", "missing-skill") == []


def test_workflow_runs_the_shared_skill_test_runner():
    workflow = WORKFLOW.read_text()

    assert "golem-powers-skill-tests" in workflow
    assert "python-version: \"3.11\"" in workflow
    assert "python -m pip install --upgrade pip pytest pytest-xdist==3.8.0" in workflow
    assert "scripts/ci/run-skill-tests.sh" in workflow


def test_skill_test_requirements_do_not_pull_optional_trace_deps():
    assert not REQUIREMENTS.exists()


def test_runner_also_runs_every_gate_eval_suite():
    # GO-5: the Stop-gate run_suite.py suites drifted (17/38, 16/38, 10/23) because
    # no CI job ran them. The runner now runs every evals/run_suite.py.
    env = {**os.environ, "RUN_SKILL_TESTS_LIST_ONLY": "1"}
    result = subprocess.run(
        [str(RUNNER)], cwd=ROOT, env=env, text=True, capture_output=True, check=True,
    )
    listed = set(result.stdout.splitlines())
    on_disk = {
        str(path.relative_to(ROOT))
        for path in (ROOT / "skills" / "golem-powers").glob("*/evals/run_suite.py")
    }
    assert on_disk, "expected gate eval suites on disk"
    assert on_disk <= listed, sorted(on_disk - listed)
    assert "skills/golem-powers/false-green-gate/evals/run_suite.py" in listed


def test_runner_runs_top_level_script_tests(tmp_path):
    # Isolate discovery from the inventory of production scripts.
    runner = tmp_path / "scripts" / "ci" / RUNNER.name
    runner.parent.mkdir(parents=True)
    shutil.copy2(RUNNER, runner)
    suite = tmp_path / "skills" / "golem-powers" / "example" / "tests"
    suite.mkdir(parents=True)
    (suite / "test_example.py").write_text("# discovery fixture\n")
    fixture = tmp_path / "scripts" / "test_discovery_fixture.py"
    fixture.write_text("raise SystemExit(0)\n")
    env = {**os.environ, "RUN_SKILL_TESTS_LIST_ONLY": "1"}
    result = subprocess.run(
        [str(runner)], cwd=tmp_path, env=env, text=True, capture_output=True, check=True,
    )
    assert "scripts/test_discovery_fixture.py" in result.stdout.splitlines()


def test_runner_uses_four_workers_and_keeps_evals_serial(tmp_path):
    runner = tmp_path / "scripts" / "ci" / RUNNER.name
    runner.parent.mkdir(parents=True)
    shutil.copy2(RUNNER, runner)
    suite = tmp_path / "skills" / "golem-powers" / "example" / "tests"
    suite.mkdir(parents=True)
    (suite / "test_example.py").write_text("# discovery fixture\n")
    eval_suite = suite.parent / "evals" / "run_suite.py"
    eval_suite.parent.mkdir()
    eval_suite.write_text("# eval fixture\n")
    fake = tmp_path / "python"
    calls = tmp_path / "calls"
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$CALLS"\nprintf "%s\\n" "$PROBE"\n')
    fake.chmod(0o755)
    result = subprocess.run([str(runner)], cwd=tmp_path, text=True,
                            capture_output=True, check=True,
                            env={**os.environ, "PYTHON_BIN": str(fake),
                                 "CALLS": str(calls), "PROBE": "env-preserved"})
    assert calls.read_text().splitlines() == [
        "-m pytest skills/golem-powers/example/tests -q -n 4 --durations=25 --durations-min=3",
        "skills/golem-powers/example/evals/run_suite.py",
    ]
    assert "env-preserved" in result.stdout
