"""Durable CLI worker waves. No model SDK; the caller supplies an argv worker.

Each worker receives JSON on stdin: instructions (identical for all units) and
unit. Its stdout must be {result: <JSON>, processed: N, total: N}, N >= 0.
Exit 75 means a pool limit; other failures remain pending without a done receipt.
"""
import concurrent.futures
import fcntl
import hashlib
import json
import math
from pathlib import Path
import subprocess

PAUSED = 75
REFUSED = 76


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".new")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def pool_reading(path, pool, threshold):
    """Fail closed on absent/stale telemetry and any exhausted window."""
    raw = json.loads(Path(path).expanduser().read_text())
    if raw.get("stale") is True:
        raise ValueError("stale usage reading")
    if pool.startswith("claude:"):
        account_id = pool.split(":", 1)[1]
        account = next((a for a in raw.get("accounts", [])
                        if str(a.get("id", a.get("name"))) == account_id), None)
        if raw.get("stale") is not False or not account or account.get("disabled"):
            raise ValueError("missing or stale account reading")
        windows = [account.get("five_hour", {}), account.get("weekly", {})]
        windows = [dict(pct=w.get("used_pct"), resets_at=w.get("resets_at")) for w in windows]
    else:
        entry = raw.get("vendors", {}).get(pool)
        if not isinstance(entry, dict) or entry.get("stale") is not False:
            raise ValueError("missing or stale pool reading")
        windows = [entry] + entry.get("windows", []) if "pct" in entry else entry.get("windows", [])
    if not windows:
        raise ValueError("missing usage windows")
    for window in windows:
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


def run_unit(wd, unit, instructions, worker, fingerprint):
    directory = receipt_dir(wd, unit)
    directory.mkdir(parents=True, exist_ok=True)
    # Capture output: workers never stream potentially private transcript content.
    try:
        child = subprocess.run(worker, input=json.dumps(dict(instructions=instructions, unit=unit)),
                               capture_output=True, text=True)
        if child.returncode == PAUSED:
            return "limit"
        if child.returncode:
            return "failed"
        payload = json.loads(child.stdout)
        denominator = {k: payload[k] for k in ("processed", "total")}
        if (any(type(v) is not int for v in denominator.values())
                or denominator["processed"] != denominator["total"] or denominator["total"] < 0):
            return "incomplete"
        atomic_json(directory / "result.json", payload["result"])
        atomic_json(directory / "denominator.json", denominator)
        # Publish last: a crash before this rename leaves the unit pending.
        atomic_json(directory / "done.json", dict(id=unit["id"], fingerprint=fingerprint,
            result_sha256=digest(payload["result"]), denominator_sha256=digest(denominator)))
        return "done"
    except (OSError, ValueError, KeyError, TypeError):
        return "failed"


def execute(args):
    wd = Path(args.workdir).resolve()
    wd.mkdir(parents=True, exist_ok=True)
    with (wd / ".run.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return execute_locked(args, wd)


def execute_locked(args, wd):
    if not 8 <= args.size <= 12 or not 0 < args.used_threshold <= 100 or not args.worker:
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
            reading = pool_reading(args.usage, args.pool, args.used_threshold)
        except (OSError, ValueError, TypeError, KeyError):
            reading = dict(pool=args.pool, resets_at=None, reason="missing, invalid or stale reading")
            atomic_json(wd / "pause.json", dict(reading, pending=[u["id"] for u in remaining]))
            return REFUSED
        if reading["refused"]:
            atomic_json(wd / "pause.json", dict(reading, pending=[u["id"] for u in remaining]))
            return REFUSED
        wave_id += 1
        wave = remaining[:args.size]
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.size) as executor:
            futures = [executor.submit(run_unit, wd, u, instructions, args.worker, fingerprints[u["id"]])
                       for u in wave]
            outcomes = [f.result() for f in futures]  # drain all siblings, even after a limit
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
