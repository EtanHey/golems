"""Process operations for headless Codex workflows."""

from __future__ import annotations

from pathlib import Path
from typing import Any
import json
import os
import re
import subprocess
import sys
import time

from .config import CodexWorkflowError, LAUNCH_FAILURE_RE
from .logs import _recognized_event


class _ProcessNotObservable(CodexWorkflowError):
    """The PID disappeared, rather than an identity sample being uncertain."""


def _identity_read_error(pid: int) -> CodexWorkflowError:
    return CodexWorkflowError(
        f"cannot read process identity for PID {pid}; run the same command again. "
        "If the same worker keeps failing, check its process by hand and correct its manifest entry."
    )


def _ps_value(pid: int, field: str) -> str:
    try:
        completed = subprocess.run(
            ["ps", "-p", str(pid), "-o", f"{field}="],
            check=False,
            text=True,
            capture_output=True,
            env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
        )
    except (OSError, UnicodeError) as exc:
        raise _identity_read_error(pid) from exc

    value = completed.stdout.strip()
    if completed.returncode == 0 and value:
        return value
    if pid > 0 and (completed.returncode, completed.stdout, completed.stderr) == (1, "", ""):
        # BSD ps and procps both report a missing PID this way. Confirm it
        # with a signal-0 existence check in case ps failed silently.
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return ""
        except (OSError, OverflowError) as exc:
            raise _identity_read_error(pid) from exc
    raise _identity_read_error(pid)


def _linux_start_ticks(pid: int) -> str:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
        # comm is parenthesized but can itself contain spaces and parentheses.
        end = raw.rindex(")")
        fields = raw[end + 1:].split()  # first field is state (field 3)
        ticks = fields[19]  # starttime is field 22
        if not ticks.isdecimal():
            raise ValueError("non-numeric start ticks")
        return ticks
    except (FileNotFoundError, ProcessLookupError) as exc:
        raise _ProcessNotObservable(f"process is not observable: {pid}") from exc
    except (OSError, ValueError, IndexError) as exc:
        raise _identity_read_error(pid) from exc


def capture_process_identity(pid: int) -> dict[str, Any]:
    """Capture fields that distinguish one process from a reused PID."""
    stat = _ps_value(pid, "stat")
    command = _ps_value(pid, "command")
    linux = sys.platform.startswith("linux")
    start_time = _linux_start_ticks(pid) if linux else _ps_value(pid, "lstart")
    if not stat or not start_time or not command:
        raise _ProcessNotObservable(f"process is not observable: {pid}")
    return {
        "pid": int(pid),
        "stat": stat,
        "start_time": start_time,
        "start_kind": "linux-start-ticks-v1" if linux else "ps-lstart-utc-v1",
        "command": command,
    }


def process_identity_alive(identity: dict[str, Any]) -> bool:
    """Return true only for the same live, non-zombie process."""
    recovery = 'Set "process": null only after confirming the original worker exited, then retry.'
    if not isinstance(identity, dict):
        raise CodexWorkflowError(f"malformed process identity: expected an object. {recovery}")
    raw_pid = identity.get("pid")
    if type(raw_pid) not in (int, str):
        raise CodexWorkflowError(f"malformed process identity: expected a positive PID. {recovery}")
    try:
        pid = int(raw_pid)
    except ValueError as exc:
        raise CodexWorkflowError(f"malformed process identity: expected a positive PID. {recovery}") from exc
    if not 0 < pid <= 2**31 - 1:
        raise CodexWorkflowError(f"malformed process identity: PID out of range. {recovery}")
    kind = identity.get("start_kind")
    # An unobserved launch records only the PID and kind so a confirmed exit
    # can still be detected.
    if kind != "unobserved":
        for field in ("command", "start_time"):
            value = identity.get(field)
            if not isinstance(value, str) or not value:
                raise CodexWorkflowError(
                    f"malformed process identity for PID {pid}: missing or invalid {field}. {recovery}"
                )
        # Compare only the unpadded ASCII decimal form emitted by /proc.
        if kind == "linux-start-ticks-v1" and not re.fullmatch(r"0|[1-9][0-9]*", identity["start_time"]):
            raise CodexWorkflowError(
                f"malformed process identity for PID {pid}: invalid Linux start_time ticks. {recovery}"
            )
    try:
        current = capture_process_identity(pid)
    except _ProcessNotObservable:
        return False
    if current["stat"].upper().startswith("Z"):
        return False
    if kind is not None and kind != current["start_kind"]:
        raise CodexWorkflowError(f"unsupported process identity kind: {kind!r}; reconcile the manifest after verifying worker exit")
    if current["command"] != identity.get("command"):
        return False
    if kind is None:
        # Old manifests stored local/locale-dependent lstart. A mismatch cannot
        # distinguish clock/TZ drift from same-command PID reuse: never finalize.
        start_time = _ps_value(current["pid"], "lstart")
        if not start_time:
            return False
        if start_time == identity.get("start_time"):
            return True
        raise CodexWorkflowError(f"legacy process identity for PID {current['pid']} is ambiguous; reconcile the manifest after verifying worker exit")
    return current["start_time"] == identity.get("start_time")


def _pid_alive(pid: int) -> bool:
    stat = _ps_value(pid, "stat")
    return bool(stat) and not stat.upper().startswith("Z")


def _launch_log_evidence(path: Path, initial_size: int) -> dict[str, Any]:
    if not path.exists() or path.stat().st_size <= initial_size:
        return {"activity": False, "failure": None}
    with path.open("rb") as handle:
        handle.seek(initial_size)
        text = handle.read().decode("utf-8", errors="replace")
    activity = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("{"):
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                event = None
            if isinstance(event, dict) and _recognized_event(event):
                activity = True
                continue
            if activity:
                continue
        if not activity and LAUNCH_FAILURE_RE.search(line):
            return {"activity": False, "failure": line}
    return {"activity": activity, "failure": None}


def verify_launch(
    *,
    pid: int,
    log_path: Path | str,
    initial_size: int,
    timeout: float,
    identity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reject dead false-green launches before reporting a worker."""
    deadline = time.monotonic() + max(timeout, 0.0)
    path = Path(log_path)
    if identity is None:
        try:
            identity = capture_process_identity(pid)
        except _ProcessNotObservable:
            pass
    last_evidence = {"activity": False, "failure": None}
    while True:
        last_evidence = _launch_log_evidence(path, initial_size)
        if last_evidence["failure"]:
            return {
                "ok": False,
                "state": "failed_launch",
                "pid": pid,
                "reason": f"launcher diagnostic: {last_evidence['failure']}",
            }
        alive = process_identity_alive(identity) if identity is not None else False
        if last_evidence["activity"]:
            return {
                "ok": True,
                "state": "running" if alive else "completed_fast",
                "pid": pid,
                "evidence": "codex_event",
            }
        now = time.monotonic()
        if now >= deadline:
            if alive:
                return {
                    "ok": True,
                    "state": "running",
                    "pid": pid,
                    "evidence": "process_alive_after_grace",
                }
            return {
                "ok": False,
                "state": "failed_launch",
                "pid": pid,
                "reason": "process exited before Codex activity",
            }
        if not alive:
            time.sleep(min(0.05, max(0.0, deadline - now)))
        else:
            time.sleep(min(0.05, max(0.0, deadline - now)))
