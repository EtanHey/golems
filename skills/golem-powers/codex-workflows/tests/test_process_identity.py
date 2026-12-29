"""Real-process identity regressions; shims never change the host clock."""

import importlib.util
import errno
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def workflow():
    entry = Path(__file__).resolve().parents[1] / "scripts" / "codex_workflows.py"
    spec = importlib.util.spec_from_file_location("identity_workflow", entry)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_harvest_requires_each_relative_path(workflow, tmp_path):
    manifest = tmp_path / "manifest.json"
    workflow.create_manifest(manifest, "example", str(tmp_path), "lead")
    log = tmp_path / "worker.log"
    log.write_text("finished")
    (tmp_path / "draft").mkdir()
    (tmp_path / "draft/report.md").write_text("draft")
    workflow.update_worker(manifest, "worker", {
        "status": "completed", "log": str(log), "worktree": str(tmp_path),
        "artifacts": ["draft/report.md", "report.md"],
    })
    with pytest.raises(workflow.CodexWorkflowError, match="missing for worker: report.md"):
        workflow.harvest_manifest(manifest, tmp_path / "output")
    assert not workflow.load_manifest(manifest)["workers"]["worker"].get("harvested_at")
    (tmp_path / "report.md").write_text("final")
    result = workflow.harvest_manifest(manifest, tmp_path / "output")
    assert len(result["workers"]["worker"]) == 3


@pytest.fixture
def live_pid():
    process = subprocess.Popen(["/bin/sleep", "30"], env={})
    try:
        yield process.pid
    finally:
        process.terminate()
        process.wait(timeout=5)


def ps_shim(tmp_path, monkeypatch, mode):
    real_ps = shutil.which("ps")
    shim = tmp_path / "ps"
    counter = tmp_path / "samples"
    shim.write_text(f"""#!{sys.executable}
import os, pathlib, subprocess, sys
args = sys.argv[1:]
result = subprocess.run([{real_ps!r}] + args, capture_output=True, text=True)
output = result.stdout
if 'lstart=' in args and result.returncode == 0:
    counter = pathlib.Path({str(counter)!r})
    n = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(n))
    if {mode!r} == 'step' and n > 1:
        output = output.strip() + ' (stepped)\\n'
    if {mode!r} == 'env':
        output = os.environ.get('TZ', '') + '/' + os.environ.get('LC_ALL', '') + '\\n'
sys.stdout.write(output)
sys.exit(result.returncode)
""")
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    return counter


def linux_proc(workflow, tmp_path, monkeypatch, pid):
    """On Darwin, exercise Linux parsing with a kernel-shaped proc fixture."""
    if sys.platform.startswith("linux"):
        return
    stat = tmp_path / "proc-stat"
    stat.write_text(f"{pid} (worker (child) name) S " + "0 " * 18 + "123456 0 0\n")
    original_path = workflow._process.Path
    monkeypatch.setattr(workflow._process, "sys", SimpleNamespace(platform="linux"), raising=False)
    monkeypatch.setattr(workflow._process, "Path", lambda value: stat if str(value) == f"/proc/{pid}/stat" else original_path(value))


def test_linux_stepped_lstart_keeps_live_worker(workflow, live_pid, tmp_path, monkeypatch):
    counter = ps_shim(tmp_path, monkeypatch, "step")
    linux_proc(workflow, tmp_path, monkeypatch, live_pid)
    identity = workflow.capture_process_identity(live_pid)
    assert workflow.process_identity_alive(identity)
    # This is a start-ticks receipt, not an accidentally matching lstart sample.
    assert identity["start_kind"] == "linux-start-ticks-v1"
    assert not counter.exists()


def test_darwin_capture_and_check_pin_timezone_and_locale(workflow, live_pid, tmp_path, monkeypatch):
    ps_shim(tmp_path, monkeypatch, "env")
    monkeypatch.setattr(workflow._process, "sys", SimpleNamespace(platform="darwin"), raising=False)
    monkeypatch.setenv("TZ", "Asia/Jerusalem")
    monkeypatch.setenv("LC_ALL", "he_IL.UTF-8")
    identity = workflow.capture_process_identity(live_pid)
    monkeypatch.setenv("TZ", "UTC")
    monkeypatch.setenv("LC_ALL", "C")
    assert workflow.process_identity_alive(identity)
    assert identity["start_time"] == "UTC/C"


def test_linux_comm_with_spaces_and_parentheses(workflow, tmp_path, monkeypatch):
    stat = tmp_path / "stat"
    stat.write_text("123 (a (nested) worker) S " + "0 " * 18 + "987654 0\n")
    monkeypatch.setattr(workflow._process, "Path", lambda _: stat)
    assert workflow._process._linux_start_ticks(123) == "987654"


@pytest.mark.parametrize("error_number, expected_error, message", [
    (errno.ESRCH, "_ProcessNotObservable", "process is not observable"),
    (errno.EACCES, "CodexWorkflowError", "cannot read process identity"),
])
def test_linux_stat_read_error_after_open(workflow, monkeypatch, error_number, expected_error, message):
    read_error = OSError(error_number, os.strerror(error_number))

    class StatFile(io.StringIO):
        def read(self, size=-1):
            raise read_error

    original_open = Path.open

    def open_stat(path, *args, **kwargs):
        if path == Path("/proc/123/stat"):
            return StatFile()
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_stat)
    with pytest.raises(getattr(workflow._process, expected_error), match=message) as caught:
        workflow._process._linux_start_ticks(123)
    assert type(caught.value) is getattr(workflow._process, expected_error)
    assert caught.value.__cause__ is read_error


def test_unreadable_linux_identity_is_uncertain_not_dead(workflow, live_pid, tmp_path, monkeypatch):
    identity = workflow.capture_process_identity(live_pid)
    stat = tmp_path / "malformed-stat"
    stat.write_text("not a kernel stat record")
    original_path = workflow._process.Path
    monkeypatch.setattr(workflow._process, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(workflow._process, "Path", lambda value: stat if str(value) == f"/proc/{live_pid}/stat" else original_path(value))
    with pytest.raises(workflow.CodexWorkflowError, match="cannot read process identity.*run the same command again"):
        workflow.process_identity_alive(identity)


@pytest.mark.parametrize("ticks", ["not-ticks", " 123", "１２３", "0123"])
def test_watch_keeps_running_worker_with_corrupt_linux_ticks(workflow, tmp_path, monkeypatch, ticks):
    current = {"pid": 42, "stat": "S", "command": "worker",
               "start_kind": "linux-start-ticks-v1", "start_time": "123"}
    monkeypatch.setattr(workflow._process, "capture_process_identity", lambda pid: current)
    manifest = tmp_path / "manifest.json"
    log = tmp_path / "worker.log"
    log.write_text('{"type":"item.completed","item":{"id":"final","type":"agent_message","text":"TASK_DONE"}}\n'
                   '{"type":"turn.completed"}\n')
    workflow.create_manifest(manifest, "fixture", str(tmp_path), "lead")
    workflow.update_worker(manifest, "active", {
        "status": "running", "process": dict(current, start_time=ticks), "log": str(log),
    })
    before = workflow.load_manifest(manifest)
    with pytest.raises(workflow.CodexWorkflowError, match="worker active: malformed process identity.*start_time"):
        workflow.watch_manifest(manifest, timeout=0)
    assert workflow.load_manifest(manifest) == before


def test_linux_ticks_distinguish_matching_and_reused_pid(workflow, monkeypatch):
    current = {"pid": 42, "stat": "S", "command": "worker",
               "start_kind": "linux-start-ticks-v1", "start_time": "123"}
    monkeypatch.setattr(workflow._process, "capture_process_identity", lambda pid: current)
    assert workflow.process_identity_alive(current)
    assert not workflow.process_identity_alive(dict(current, start_time="122"))


def test_reused_pid_and_changed_command_are_dead(workflow, live_pid):
    identity = workflow.capture_process_identity(live_pid)
    other = str(int(identity["start_time"]) + 1) if identity["start_kind"] == "linux-start-ticks-v1" else "different"
    assert not workflow.process_identity_alive(dict(identity, start_time=other))
    assert not workflow.process_identity_alive(dict(identity, command="different"))


def test_sweep_does_not_finalize_live_worker_after_lstart_step(workflow, live_pid, tmp_path, monkeypatch):
    ps_shim(tmp_path, monkeypatch, "step")
    linux_proc(workflow, tmp_path, monkeypatch, live_pid)
    manifest = tmp_path / "manifest.json"
    workflow.create_manifest(manifest, "fixture", str(tmp_path), "lead")
    workflow.update_worker(manifest, "worker", {"status": "running", "process": workflow.capture_process_identity(live_pid)})
    monkeypatch.setattr(workflow._runs, "finalize_worker", lambda *_: pytest.fail("live worker finalized"))
    assert workflow.watch_manifest(manifest, timeout=0) == 124
    assert workflow.load_manifest(manifest)["workers"]["worker"]["status"] == "running"
    assert workflow.verify_launch(pid=live_pid, log_path=tmp_path / "log", initial_size=0, timeout=0)["state"] == "running"


@pytest.mark.parametrize("finished_name, live_name", [
    ("a-finished", "b-live"),
    ("b-finished", "a-live"),
], ids=["finished-first", "uncertain-first"])
def test_watch_preserves_live_worker_when_ps_fails(workflow, tmp_path, finished_name, live_name):
    manifest = tmp_path / "manifest.json"
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    log = tmp_path / "worker.log"
    log.write_text('{"type":"item.completed","item":{"id":"final","type":"agent_message","text":"TASK_DONE"}}\n'
                   '{"type":"turn.completed"}\n')
    workflow.create_manifest(manifest, "fixture", str(tmp_path), "lead")
    watch = [sys.executable, workflow.__file__, "watch", "--manifest", str(manifest), "--timeout", "0"]
    watch_env = {"PATH": os.defpath, "HOME": str(tmp_path)}
    child = subprocess.Popen(["/bin/sleep", "30"], env={})
    try:
        workflow.update_worker(manifest, finished_name, {"status": "running", "log": str(log)})
        workflow.update_worker(manifest, live_name, {
            "status": "running", "process": workflow.capture_process_identity(child.pid),
            "log": str(log), "worktree": str(worktree), "lease_id": "fixture-lease",
        })
        before = workflow.load_manifest(manifest)["workers"][live_name]
        shim = tmp_path / "ps"
        shim.write_text("#!/bin/sh\nprintf 'ps: fixture failure\\n' >&2\nexit 1\n")
        shim.chmod(0o755)
        result = subprocess.run(
            watch, capture_output=True, text=True, timeout=5,
            env={**watch_env, "PATH": str(tmp_path)},
        )

        workers = workflow.load_manifest(manifest)["workers"]
        print(f"watch exit={result.returncode}; {finished_name}={workers[finished_name]['status']}; "
              f"{live_name}={workers[live_name]['status']}; child_alive={child.poll() is None}")
        print(result.stderr.strip())
        assert child.poll() is None
        assert workers[live_name] == before
        assert result.returncode == 1
        assert f"cannot read process identity for PID {child.pid}" in result.stderr
        assert workers[finished_name]["status"] == "completed"
        assert live_name in result.stderr
        assert "run the same command again" in result.stderr
        assert worktree.is_dir()

        assert subprocess.run(watch, capture_output=True, timeout=5, env=watch_env).returncode == 124
        assert workflow.load_manifest(manifest)["workers"][live_name]["status"] == "running"
    finally:
        child.terminate()
        child.wait(timeout=5)

    assert subprocess.run(watch, capture_output=True, timeout=5, env=watch_env).returncode == 0
    assert workflow.load_manifest(manifest)["workers"][live_name]["status"] == "completed"


def test_watch_reports_every_uncertain_worker_after_finalizing(workflow, live_pid, tmp_path):
    manifest = tmp_path / "manifest.json"
    log = tmp_path / "worker.log"
    log.write_text('{"type":"item.completed","item":{"id":"final","type":"agent_message","text":"TASK_DONE"}}\n'
                   '{"type":"turn.completed"}\n')
    workflow.create_manifest(manifest, "fixture", str(tmp_path), "lead")
    workflow.update_worker(manifest, "a-preparing", {"status": "preparing"})
    workflow.update_worker(manifest, "b-unobserved", {
        "status": "running", "process": {"pid": live_pid, "start_kind": "unobserved"},
    })
    workflow.update_worker(manifest, "c-finished", {"status": "running", "log": str(log)})
    before = workflow.load_manifest(manifest)["workers"]

    with pytest.raises(workflow.CodexWorkflowError) as caught:
        workflow.watch_manifest(manifest, timeout=0)

    workers = workflow.load_manifest(manifest)["workers"]
    assert workers["c-finished"]["status"] == "completed"
    assert workers["a-preparing"] == before["a-preparing"]
    assert workers["b-unobserved"] == before["b-unobserved"]
    for detail in ("a-preparing", "preparation owner missing or exited", "b-unobserved", "unsupported process identity kind"):
        assert detail in str(caught.value)


@pytest.mark.parametrize("script", [
    "#!/bin/sh\nexit 1\n",  # Same exit tuple as a missing PID, but the child is alive.
    "#!/bin/sh\nprintf 'partial output\\n'\nexit 1\n",
    "#!/bin/sh\nkill -TERM $$\n",
    "#!/bin/sh\nexit 0\n",
    None,  # No ps executable on PATH.
])
def test_ps_failure_is_a_process_identity_error(workflow, live_pid, tmp_path, monkeypatch, script):
    if script is not None:
        shim = tmp_path / "ps"
        shim.write_text(script)
        shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(workflow.CodexWorkflowError, match=f"cannot read process identity for PID {live_pid}"):
        workflow._ps_value(live_pid, "stat")


@pytest.mark.parametrize("missing_name, finished_name", [
    ("a-missing-log", "c-finished"),
    ("c-missing-log", "a-finished"),
], ids=["missing-first", "finished-first"])
def test_watch_reports_finalization_and_identity_errors(
    workflow, live_pid, tmp_path, missing_name, finished_name,
):
    manifest = tmp_path / "manifest.json"
    log = tmp_path / "finished.log"
    log.write_text('{"type":"item.completed","item":{"id":"final","type":"agent_message","text":"TASK_DONE"}}\n'
                   '{"type":"turn.completed"}\n')
    with subprocess.Popen(["/bin/sleep", "30"], env={}) as child:
        try:
            exited = workflow.capture_process_identity(child.pid)
        finally:
            child.terminate()
            child.wait(timeout=5)
    workflow.create_manifest(manifest, "fixture", str(tmp_path), "lead")
    workflow.update_worker(manifest, missing_name, {
        "status": "running", "log": str(tmp_path / "missing.log"), "process": exited,
    })
    workflow.update_worker(manifest, finished_name, {
        "status": "running", "log": str(log), "process": exited,
    })
    workflow.update_worker(manifest, "b-unobserved", {
        "status": "running", "process": {"pid": live_pid, "start_kind": "unobserved"},
    })
    before = workflow.load_manifest(manifest)["workers"]
    result = subprocess.run(
        [sys.executable, workflow.__file__, "watch", "--manifest", str(manifest), "--timeout", "10"],
        capture_output=True, text=True, timeout=5, env={"PATH": os.defpath, "HOME": str(tmp_path)},
    )

    workers = workflow.load_manifest(manifest)["workers"]
    print(f"watch exit={result.returncode}; {finished_name}={workers[finished_name]['status']}; "
          f"missing_named={missing_name in result.stderr}; uncertain_named={'b-unobserved' in result.stderr}")
    assert result.returncode == 1
    assert workers[missing_name] == before[missing_name]
    assert workers["b-unobserved"] == before["b-unobserved"]
    assert workers[finished_name]["status"] == "completed"
    assert f"worker {missing_name}: could not finalize" in result.stderr
    assert "worker b-unobserved: unsupported process identity kind" in result.stderr


@pytest.mark.parametrize("invalid", [
    {"pid": "abc"}, {}, {"pid": 1}, [], {"pid": 0, "start_kind": "unobserved"},
])
def test_watch_keeps_malformed_identity(workflow, tmp_path, invalid):
    manifest = tmp_path / "manifest.json"
    log = tmp_path / "worker.log"
    log.write_text("")
    workflow.create_manifest(manifest, "fixture", str(tmp_path), "lead")
    workflow.update_worker(manifest, "malformed", {
        "status": "running", "process": invalid, "log": str(log),
    })
    before = workflow.load_manifest(manifest)["workers"]
    result = subprocess.run(
        [sys.executable, workflow.__file__, "watch", "--manifest", str(manifest), "--timeout", "0"],
        capture_output=True, text=True, timeout=5, env={"PATH": os.defpath, "HOME": str(tmp_path)},
    )

    after = workflow.load_manifest(manifest)["workers"]
    print(f"watch exit={result.returncode}; malformed={after['malformed']['status']}; "
          f"malformed_named={'worker malformed:' in result.stderr}")
    assert result.returncode == 1
    assert after == before
    assert "worker malformed: malformed process identity" in result.stderr
    assert 'Set "process": null only after confirming the original worker exited' in result.stderr


def test_harvest_process_read_failure_advises_retry(workflow, live_pid, tmp_path):
    manifest = tmp_path / "manifest.json"
    workflow.create_manifest(manifest, "fixture", str(tmp_path), "lead")
    workflow.update_worker(manifest, "worker", {
        "status": "completed", "process": workflow.capture_process_identity(live_pid),
    })
    result = subprocess.run(
        [sys.executable, workflow.__file__, "harvest", "--manifest", str(manifest)],
        capture_output=True, text=True, timeout=5, env={"PATH": str(tmp_path), "HOME": str(tmp_path)},
    )

    print(f"harvest exit={result.returncode}; {result.stderr.strip()}")
    assert result.returncode == 1
    assert "run the same command again" in result.stderr


def legacy_identity(workflow, pid):
    identity = workflow.capture_process_identity(pid)
    identity.pop("start_kind", None)
    identity["start_time"] = workflow._ps_value(pid, "lstart")
    return identity


def test_legacy_matching_identity_live_and_exited_identity_dead(workflow, live_pid):
    identity = legacy_identity(workflow, live_pid)
    assert workflow.process_identity_alive(identity)
    assert not workflow.process_identity_alive(dict(identity, command="other process"))
    child = subprocess.Popen(["/bin/sleep", "30"])
    exited = legacy_identity(workflow, child.pid)
    child.terminate()
    child.wait(timeout=5)
    assert not workflow.process_identity_alive(exited)


def test_legacy_worker_reaped_between_identity_samples_counts_as_gone(workflow, monkeypatch):
    with subprocess.Popen(["/bin/sleep", "30"], env={}) as child:
        try:
            identity = legacy_identity(workflow, child.pid)
            capture = workflow._process.capture_process_identity

            def capture_before_exit(pid):
                current = capture(pid)
                assert not current["stat"].upper().startswith("Z")
                child.terminate()
                child.wait(timeout=5)
                return current

            monkeypatch.setattr(workflow._process, "capture_process_identity", capture_before_exit)
            assert not workflow.process_identity_alive(identity)
        finally:
            if child.poll() is None:
                child.terminate()


@pytest.mark.parametrize("consumer", ["predicate", "sweep", "cleanup", "harvest", "launch"])
def test_legacy_ambiguous_start_refuses_finalization(workflow, live_pid, tmp_path, consumer):
    identity = dict(legacy_identity(workflow, live_pid), start_time="old timezone or reused PID")
    manifest = tmp_path / "manifest.json"
    workflow.create_manifest(manifest, "fixture", str(tmp_path), "lead")
    workflow.update_worker(manifest, "worker", {"status": "running", "process": identity, "harvested_at": "fixture"})
    before = json.loads(manifest.read_text())
    calls = {
        "predicate": lambda: workflow.process_identity_alive(identity),
        "sweep": lambda: workflow.watch_manifest(manifest, timeout=0),
        "cleanup": lambda: workflow.cleanup_worker(manifest, "worker"),
        "harvest": lambda: workflow.harvest_manifest(manifest, tmp_path / "harvest"),
        "launch": lambda: workflow.verify_launch(pid=live_pid, log_path=tmp_path / "log", initial_size=0, timeout=0, identity=identity),
    }
    with pytest.raises(workflow.CodexWorkflowError, match="legacy.*identity.*reconcile"):
        calls[consumer]()
    assert json.loads(manifest.read_text()) == before


@pytest.mark.parametrize("phase", ["verify", "capture"])
def test_launch_retains_uncertain_pid_and_blocks_sweep(workflow, live_pid, tmp_path, monkeypatch, phase):
    preparation_owner = workflow.capture_process_identity(os.getpid())
    manifest = tmp_path / "manifest.json"
    workflow.create_manifest(manifest, "fixture", str(tmp_path), "lead")
    monkeypatch.setattr(workflow, "preflight_launch_inputs", lambda **_: None)
    monkeypatch.setattr(workflow._workers, "git_common_dir", lambda _: tmp_path)
    monkeypatch.setattr(workflow._workers, "lifecycle_tool", lambda *a, **kw: None)
    monkeypatch.setattr(workflow._workers, "_run_git", lambda *a, **kw: SimpleNamespace(stdout="fixture-head\n"))
    def create(**kwargs):
        Path(kwargs["worktree"]).mkdir(parents=True)
        return "master"
    monkeypatch.setattr(workflow, "create_worker_worktree", create)
    monkeypatch.setattr(workflow, "build_launch_argv", lambda **_: (["fixture"], "fixture"))
    monkeypatch.setattr(workflow._workers.subprocess, "Popen", lambda *_, **__: SimpleNamespace(pid=live_pid))
    def uncertain(*_, **__):
        raise workflow.CodexWorkflowError("cannot read process identity; reconcile the manifest")
    monkeypatch.setattr(workflow._workers, "verify_launch", uncertain if phase == "verify" else lambda **_: {"ok": True})
    monkeypatch.setattr(workflow._workers, "capture_process_identity",
                        lambda pid: preparation_owner if pid == os.getpid() else uncertain(pid))
    result = workflow.launch_worker(manifest_path=manifest, repo=tmp_path, run_root=tmp_path, worker_name="worker", brief=tmp_path / "brief", lead="lead", model="fixture", effort="high", report_dirs=[], artifacts=[])
    assert not result["ok"]
    worker = workflow.load_manifest(manifest)["workers"]["worker"]
    assert worker["status"] == "running" and worker["pid"] == live_pid and worker["launched_at"]
    assert worker["process"] == {"pid": live_pid, "start_kind": "unobserved"}
    # Restore Popen for the real ps subprocesses used by the shared guard.
    monkeypatch.undo()
    with pytest.raises(workflow.CodexWorkflowError, match="unobserved.*reconcile"):
        workflow.watch_manifest(manifest, timeout=0)
