"""Durable CLI worker waves. No model SDK; the caller supplies an argv worker.

Each worker receives JSON on stdin: instructions (identical for all units) and
unit. Its stdout must be {result: <JSON>, processed: N, total: N}, N >= 0.
Exit 75 means a pool limit; other failures remain pending without a done receipt.
"""
import concurrent.futures
import fcntl
from datetime import datetime, timezone
import hashlib
import json
import math
import os
import signal
from pathlib import Path
import subprocess
import threading

PAUSED = 75
REFUSED = 76


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".new")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def check_age(entry, fallback, max_age):
    if max_age is None:  # historical scoring snapshots, not launch admission
        return
    stamp = entry.get("observed_at", entry.get("generated_at")) or fallback.get("observed_at", fallback.get("generated_at"))
    if not isinstance(stamp, str):
        raise ValueError("missing observation timestamp")
    observed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if observed.tzinfo is None:
        raise ValueError("observation timestamp requires timezone")
    age = (datetime.now(timezone.utc) - observed).total_seconds()
    if not -60 <= age <= max_age:
        raise ValueError("observation timestamp too old or in future")


def pool_reading(path, pool, threshold, max_age=1800):
    """Fail closed on absent/stale telemetry and any exhausted window."""
    raw = json.loads(Path(path).expanduser().read_text())
    if raw.get("stale") is True:
        raise ValueError("stale usage reading")
    if pool.startswith("claude:"):
        account_id = pool.split(":", 1)[1]
        account = next((a for a in raw.get("accounts", [])
                        if account_id in {str(a.get("id")), str(a.get("label")), str(a.get("name"))}), None)
        if (raw.get("stale") is not False or not account or account.get("disabled")
                or account.get("stale", raw.get("stale")) is not False):
            raise ValueError("missing or stale account reading")
        check_age(account, raw, max_age)
        windows = [account.get("five_hour", {}), account.get("weekly", {})]
        windows = [dict(w, pct=w.get("used_pct")) for w in windows if w.get("absent") is not True]
        entry = account
    else:
        entry = raw.get("vendors", {}).get(pool)
        if not isinstance(entry, dict) or entry.get("stale") is not False:
            raise ValueError("missing or stale pool reading")
        check_age(entry, raw, max_age)
        windows = [entry] + entry.get("windows", []) if "pct" in entry else entry.get("windows", [])
    if not windows:
        raise ValueError("missing usage windows")
    for window in windows:
        if window.get("stale") is True:
            raise ValueError("stale usage window")
        check_age(window, {**raw, **entry}, max_age)
        pct = window.get("pct")
        if (type(pct) not in (int, float) or not math.isfinite(pct) or not 0 <= pct <= 100
                or not window.get("resets_at")):
            raise ValueError("missing or invalid usage window")
    worst = max(windows, key=lambda w: w["pct"])
    return dict(pool=pool, pct=worst["pct"], resets_at=worst["resets_at"],
                refused=any(w["pct"] >= threshold for w in windows))


def receipt_dir(wd, unit):
    return wd / "units" / hashlib.sha256(unit["id"].encode()).hexdigest()


def complete(directory, fingerprint):
    done = directory / "done.json"
    if not done.exists():
        return False
    try:
        receipt = json.loads(done.read_text())
        denominator = json.loads((directory / "denominator.json").read_text())
        result = json.loads((directory / "result.json").read_text())
        return (receipt["fingerprint"] == fingerprint
                and receipt["result_sha256"] == digest(result)
                and receipt["denominator_sha256"] == digest(denominator)
                and type(denominator["processed"]) is int
                and type(denominator["total"]) is int
                and denominator["processed"] == denominator["total"] >= 0)
    except (OSError, ValueError, KeyError, TypeError):
        return False


class WorkerGroups:
    """Own every launched process group through shutdown and receipt publication."""
    def __init__(self):
        self.lock = threading.RLock()
        self.groups = {}
        self.stopping = False

    def launch(self, worker):
        with self.lock:
            if self.stopping:
                return None
            child = subprocess.Popen(worker, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, start_new_session=True)
            self.groups[child.pid] = child
            return child

    @staticmethod
    def terminate(groups):
        live = []
        for child in groups:
            # Reap an exited owned leader before signalling a potentially zombie-only
            # group: Darwin can otherwise return EPERM instead of ESRCH.
            child.poll()
            try:
                os.killpg(child.pid, signal.SIGTERM)
                live.append(child)
            except ProcessLookupError:
                pass
        if live:
            threading.Event().wait(0.2)
            for child in live:
                child.poll()  # TERM may have ended the leader during the grace wait
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def finish(self, pgid):
        with self.lock:
            # Keep ownership while killing descendants even after their leader exits.
            if pgid in self.groups:
                child = self.groups.pop(pgid)
                self.terminate([child])

    def stop(self):
        with self.lock:
            self.stopping = True
            owned = list(self.groups.values())
            self.groups.clear()  # idempotent: never signal an already-terminated group again
            self.terminate(owned)


def run_unit(wd, unit, instructions, worker, fingerprint, timeout, groups):
    directory = receipt_dir(wd, unit)
    directory.mkdir(parents=True, exist_ok=True)
    child = None
    try:
        child = groups.launch(worker)
        if child is None:
            return "cancelled"
        try:
            output, _ = child.communicate(json.dumps(dict(instructions=instructions, unit=unit)), timeout=timeout)
        except subprocess.TimeoutExpired:
            groups.finish(child.pid)
            child.communicate()
            return "timeout"
        if child.returncode == PAUSED:
            return "limit"
        if child.returncode:
            return "failed"
        payload = json.loads(output)
        denominator = {k: payload[k] for k in ("processed", "total")}
        if (any(type(v) is not int for v in denominator.values())
                or denominator["processed"] != denominator["total"] or denominator["total"] < 0):
            return "incomplete"
        with groups.lock:
            if groups.stopping:
                return "cancelled"
            atomic_json(directory / "result.json", payload["result"])
            atomic_json(directory / "denominator.json", denominator)
            atomic_json(directory / "done.json", dict(id=unit["id"], fingerprint=fingerprint,
                result_sha256=digest(payload["result"]), denominator_sha256=digest(denominator)))
        return "done"
    except (OSError, ValueError, KeyError, TypeError):
        return "failed"
    finally:
        if child is not None:
            groups.finish(child.pid)
            child.wait()


def execute(args):
    wd = Path(args.workdir).resolve()
    wd.mkdir(parents=True, exist_ok=True)
    groups = WorkerGroups()
    def interrupted(signum, _frame):
        groups.stop()
        raise SystemExit(128 + signum)
    previous = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        with (wd / ".run.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                return execute_locked(args, wd, groups)
            finally:
                groups.stop()
    finally:
        try:
            groups.stop()
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)


def execute_locked(args, wd, groups):
    if not 8 <= args.size <= 12 or not 0 < args.used_threshold <= 100 or not args.worker or args.max_age <= 0 or args.unit_timeout <= 0:
        raise ValueError("run requires size 8..12, threshold (0,100], and --worker argv")
    units = json.loads(Path(args.units).read_text())
    if not isinstance(units, list) or not units:
        raise ValueError("units must be a nonempty JSON array")
    ids = [u["id"] for u in units]
    if any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
        raise ValueError("unit ids must be unique nonempty strings")
    instructions = Path(args.instructions).read_text()
    fingerprints = {u["id"]: digest([u, instructions, args.worker]) for u in units}
    # Pin the whole run: resume cannot silently reuse receipts for changed work.
    identity = dict(fingerprint=digest([units, instructions, args.worker]), pool=args.pool)
    manifest = wd / "run.json"
    if manifest.exists():
        if json.loads(manifest.read_text()) != identity:
            raise ValueError("run inputs changed; use a separate workdir")
        if not args.resume:
            raise ValueError("existing run requires --resume")
    else:
        atomic_json(manifest, identity)
    pending = lambda: [u for u in units if not complete(receipt_dir(wd, u), fingerprints[u["id"]])]
    remaining = pending()
    wave_id = 0
    while remaining:
        try:
            reading = pool_reading(args.usage, args.pool, args.used_threshold, args.max_age)
        except (OSError, ValueError, TypeError, KeyError):
            reading = dict(pool=args.pool, resets_at=None, reason="missing, invalid or stale reading")
            atomic_json(wd / "pause.json", dict(reading, pending=[u["id"] for u in remaining]))
            return REFUSED
        if reading["refused"]:
            atomic_json(wd / "pause.json", dict(reading, pending=[u["id"] for u in remaining]))
            return REFUSED
        wave_id += 1
        wave = remaining[:args.size]
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=args.size)
        try:
            futures = [executor.submit(run_unit, wd, u, instructions, args.worker,
                                       fingerprints[u["id"]], args.unit_timeout, groups) for u in wave]
            outcomes = [f.result() for f in futures]  # drain healthy siblings after a limit
        except BaseException:
            groups.stop()  # kill before shutdown waits for outstanding futures
            raise
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
        remaining = pending()
        atomic_json(wd / "batch.json", dict(processed=len(units) - len(remaining), total=len(units),
                    accepted=not remaining, wave=wave_id, outcomes=outcomes))
        if "limit" in outcomes:
            atomic_json(wd / "pause.json", dict(pool=args.pool, resets_at=reading["resets_at"],
                        pending=[u["id"] for u in remaining], reason="limit"))
            return PAUSED
        if any(outcome != "done" for outcome in outcomes):
            return 1
    atomic_json(wd / "batch.json", dict(processed=len(units), total=len(units), accepted=True))
    if (wd / "pause.json").exists():
        (wd / "pause.json").unlink()
    print(f"processed={len(units)} total={len(units)} accepted=true")
    return 0
