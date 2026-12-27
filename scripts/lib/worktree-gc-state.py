#!/usr/bin/env python3
"""Read-only T3 liveness and durable, atomic stale-work owner reports."""
import datetime
from contextlib import closing
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import sqlite3
import time
from urllib.parse import quote


def keep_marker(admin, now):
    """Return the marker's CLI exit code and one-line diagnostic."""
    marker = Path(admin) / "golems-keep.json"
    try:
        fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return 0, ""
    except OSError:
        return 3, "WARNING: malformed KEEP marker (cannot open regular file)"
    try:
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError()
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError()
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or set(data) != {"who", "why", "expires"}:
            raise ValueError()
        if not all(isinstance(value, str) and value.strip() and value.isprintable()
                   for value in data.values()):
            raise ValueError()
        expires = data["expires"]
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", expires):
            raise ValueError()
        deadline = datetime.datetime.fromisoformat(expires[:-1] + "+00:00")
        current = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
        if deadline - current > datetime.timedelta(days=14):
            raise ValueError()
    except (OSError, ValueError, RecursionError):
        return 3, "WARNING: malformed KEEP marker (expected who, why and UTC expiry within 14 days)"
    detail = f'{data["who"]}: {data["why"]} (expires {expires})'
    if deadline <= current:
        return 0, "expired KEEP marker: " + detail
    return 3, "KEEP marker: " + detail


PENDING = (
    ("runs", "status NOT IN ('completed','cancelled','failed','interrupted','rolled_back')"),
    ("provider_sessions", "status NOT IN ('stopped','ready')"),
    ("runtime_requests", "status NOT IN ('resolved','expired','cancelled')"),
    ("provider_threads", "status NOT IN ('idle','not_loaded') OR coalesce(json_array_length(payload_json,'$.pendingBackgroundTasks'),0)>0"),
    ("turn_items", "status NOT IN ('completed','failed','interrupted','cancelled')"),
)


def snapshot_database(destination):
    """Copy proof inputs under one source read transaction, excluding completed history."""
    db = os.environ.get("WORKTREE_GC_T3_DB", os.path.expanduser("~/.t3/userdata/statev2.sqlite"))
    tables = {
        "orchestration_v2_projection_threads": "json_extract(payload_json,'$.worktreePath') IS NOT NULL",
        "projection_projects": "1",
        "scheduled_tasks": "enabled IS NULL OR enabled!=0",
    }
    for table, condition in PENDING:
        tables["orchestration_v2_projection_" + table] = "thread_id IN (SELECT thread_id FROM orchestration_v2_projection_threads WHERE json_extract(payload_json,'$.worktreePath') IS NOT NULL) AND (status IS NULL OR " + condition + ")"
    stage = destination + ".pending." + str(os.getpid())
    with closing(sqlite3.connect("file:" + quote(os.path.abspath(db), safe="/") + "?mode=ro", uri=True, timeout=3)) as source:
        source.execute("BEGIN")
        with closing(sqlite3.connect(stage)) as target:
            for table, condition in tables.items():
                found = source.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
                if found is None:
                    continue  # Missing schema stays missing: each consuming proof fails closed.
                target.execute(found[0])
                cursor = source.execute("SELECT * FROM " + table + " WHERE " + condition)
                marks = ','.join('?' for _ in cursor.description)
                target.executemany("INSERT INTO " + table + " VALUES (" + marks + ")", cursor)
            target.commit()
    os.replace(stage, destination)


def thread_rows(db):
    active = "('running','starting','queued','waiting','preparing')"
    query = f"""
      WITH bound AS (SELECT thread_id,payload_json,deleted_at FROM orchestration_v2_projection_threads
        WHERE json_extract(payload_json,'$.worktreePath') IS NOT NULL)
      SELECT json_object('id',thread_id,'settled',json_extract(payload_json,'$.settledAt'),
        'payload',json(payload_json),'created',json_extract(payload_json,'$.createdAt'),'deleted_at',deleted_at,
        'owner',coalesce(json_extract(payload_json,'$.lineage.rootThreadId'),
                         json_extract(payload_json,'$.lineage.parentThreadId')),
        'active',EXISTS(SELECT 1 FROM orchestration_v2_projection_runs r
          WHERE r.thread_id=bound.thread_id AND r.status IN {active}) OR
          EXISTS(SELECT 1 FROM orchestration_v2_projection_provider_sessions s
          WHERE s.thread_id=bound.thread_id AND s.status IN {active})) FROM bound;
    """
    result = subprocess.run(["sqlite3", "file:" + quote(os.path.abspath(db), safe="/") + "?mode=ro",
                             ".timeout 3000", query], check=True, capture_output=True, text=True, timeout=10)
    rows = [json.loads(row) for row in result.stdout.splitlines()]
    for row in rows:
        candidate = row['payload']['worktreePath']
        if not isinstance(candidate, str) or not candidate or not os.path.isabs(candidate) or '\0' in candidate:
            print('worktree-path-invalid: skipped row ' + str(row['id']), file=sys.stderr)
            continue
        try:
            real = os.path.realpath(candidate)
        except (OSError, ValueError):
            print('worktree-path-invalid: skipped row ' + str(row['id']), file=sys.stderr)
            continue
        yield real, row


def index_threads(db):
    # The disk row reads the same immutable projection for every worktree.
    # Resolve bindings once, retaining every matching thread, including aliases.
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE plan_threads(path TEXT, row_json TEXT)")
        conn.executemany("INSERT INTO plan_threads VALUES (?,?)",
                         ((path, json.dumps(row)) for path, row in thread_rows(db)))
        conn.execute("CREATE INDEX plan_paths ON plan_threads(path)")


def t3_threads(path):
    db = os.environ.get("WORKTREE_GC_T3_SNAPSHOT") or os.environ.get("WORKTREE_GC_T3_DB", os.path.expanduser("~/.t3/userdata/statev2.sqlite"))
    real = os.path.realpath(path)
    if os.environ.get("WORKTREE_GC_PLAN_INDEX") == "1":
        with closing(sqlite3.connect("file:" + quote(os.path.abspath(db), safe="/") + "?mode=ro", uri=True)) as conn:
            return [json.loads(row) for row, in conn.execute(
                "SELECT row_json FROM plan_threads WHERE path=?", (real,))]
    return [row for candidate, row in thread_rows(db) if candidate == real]


def t3_roots():
    roots = ["~/.t3/worktrees", *os.environ.get("WORKTREE_GC_T3_ROOTS", "").splitlines()]
    print("\n".join(os.path.realpath(os.path.expanduser(root.strip()))
                    for root in roots if root.strip()))


def symlink_targets():
    def visit(directory, depth):
        if os.path.islink(directory):
            yield directory, os.path.realpath(directory)
        if depth == 3 or not os.path.isdir(directory):
            return
        with os.scandir(directory) as entries:
            for entry in entries:
                yield from visit(entry.path, depth + 1)

    for root in ("~/.agents", "~/.codex", "~/.claude/skills", "~/.claude/hooks", "~/.golems"):
        yield from visit(os.path.expanduser(root), 0)


def live_symlink(path):
    path = os.path.realpath(path)
    snapshot = os.environ.get("WORKTREE_GC_SYMLINK_SNAPSHOT")
    targets = json.loads(Path(snapshot).read_text()) if snapshot else symlink_targets()
    for directory, target in targets:
        if target == path or target.startswith(path + os.sep):
            print("live-symlink-target " + directory)
            return True
    return False


def add_report(journal, repo, path, branch, reason, detail, stage="processing"):
    if reason == "ERROR":
        detail = " ".join(detail.split())[:400]
        with open(journal, "a") as out:
            out.write(json.dumps(dict(owner=repo, repo=repo, path=path, branch=branch,
                                     size_bytes=None, reason=reason, detail=detail,
                                     birth_epoch=None, stage=stage)) + "\n")
        return
    # Sibling exclusions may not be Git worktrees at all. Never infer their
    # admin/owner from a containing repo, a foreign registration or a symlink.
    sibling_exclusion = reason == "KEEP-out-of-scope"
    try:
        admin = None if sibling_exclusion else subprocess.check_output(["git", "-C", path, "rev-parse", "--absolute-git-dir"], text=True).strip()
    except (OSError, subprocess.SubprocessError):
        if reason != "KEEP-undetermined":
            raise
        admin, branch = None, "unknown"
    # Birth time, never mtime: status/fetch must not make stale work look new.
    birth = None
    for flags in (["-f", "%B"], ["-c", "%W"]) if admin else ():
        value = subprocess.run(["stat", *flags, admin], capture_output=True, text=True)
        if value.returncode == 0 and value.stdout.strip().isdigit():
            birth = int(value.stdout.strip())
            break
    if reason not in ("KEEP-undetermined", "KEEP-busy", "KEEP-out-of-scope") and (not birth or time.time() - birth < 72 * 3600):
        return
    owner = repo
    try:
        threads = [] if sibling_exclusion else t3_threads(path)
        owners = {t["owner"] or t["id"] for t in threads}
        if len(owners) == 1:
            owner = owners.pop()
    except (OSError, ValueError, subprocess.SubprocessError):
        pass  # Reporting falls back to repo; the removal gate fails closed.
    size = None
    try:
        measured = subprocess.run(["du", "-sk", path], capture_output=True, text=True)
        if measured.returncode == 0:
            size = int(measured.stdout.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    if size is None:
        print(f"report size unknown: {path} (du failed or returned invalid output)", file=sys.stderr)
    with open(journal, "a") as out:
        out.write(json.dumps(dict(owner=owner, repo=repo, path=path, branch=branch,
                                 size_bytes=size, reason=reason, detail=detail,
                                 birth_epoch=birth)) + "\n")


def finish_report(journal, directory, run_status, publish):
    import fcntl
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    owners = {}
    t3_managed_skips = {}
    for line in Path(journal).read_text().splitlines():
        row = json.loads(line)
        if row.get("kind") == "t3-managed":
            t3_managed_skips[row["repo"]] = row["count"]
        else:
            owners.setdefault(row.pop("owner"), []).append(row)
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    error_count = sum(row["reason"] == "ERROR" for rows in owners.values() for row in rows)
    status = "partial" if error_count or int(run_status) not in (0, 3) else "complete"
    report = dict(generated_at=now, status=status, error_count=error_count,
                  exit_status=int(run_status), owners=owners,
                  t3_managed_skips=t3_managed_skips)
    md = [f"# Worktree GC owner report\n\n{now}; status={status}; errors={error_count}; exit={run_status}\n"]
    for repo, count in sorted(t3_managed_skips.items()):
        md.append(f"- `{repo}`: {count} skip - t3-managed (T3 storageCleanup owns it)\n")
    for owner, rows in sorted(owners.items()):
        md.append(f"## {owner}\n")
        for row in rows:
            stage = f" [{row['stage']}]" if row['reason'] == "ERROR" else ""
            md.append(f"- `{row['path']}` · `{row['branch']}` · {row['size_bytes']} bytes · {row['reason']}{stage}: {row['detail']}\n")
    if not owners:
        md.append("No undetermined stalls or stale KEEP rows older than 72 hours.\n")
    # Serialize publishers, not deletion decisions; readers see complete files.
    with (directory / ".report.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        json_content = json.dumps(report, indent=2) + "\n"
        md_content = "\n".join(md)
        # JSON is authoritative: replace markdown first, JSON last. Matching
        # generated_at values let readers detect a pair read across publication.
        artifacts = (("latest.md", md_content), ("latest.json", json_content)) if int(publish) else ()
        current = (("last-run.md", md_content), ("last-run.json", json_content))
        for name, content in (*artifacts, *current):
            stage = directory / f".{name}.{os.getpid()}"
            try:
                stage.write_text(content)
                os.replace(stage, directory / name)
            finally:
                stage.unlink(missing_ok=True)
        with (directory / "receipts.jsonl").open("a") as out:
            out.write(json.dumps(dict(at=now, exit_status=int(run_status),
                                     retained=sum(map(len, owners.values())), journal=journal)) + "\n")


if __name__ == "__main__":
    try:
        command, *args = sys.argv[1:]
        if command == "keep-marker":
            code, detail = keep_marker(args[0], float(args[1]) if len(args) > 1 else time.time())
            if detail:
                print(detail)
            sys.exit(code)
        elif command == "snapshot":
            snapshot_database(args[0])
        elif command == "plan-index":
            index_threads(args[0])
        elif command == "symlinks":
            Path(args[0]).write_text(json.dumps(list(symlink_targets())))
        elif command == "roots":
            t3_roots()
        elif command in ("t3-finished", "t3-settled"):
            threads = t3_threads(args[0])
            if not threads:
                raise ValueError("no bound thread")
            for t in threads:
                p = t["payload"]
                # Shell-derived active/pending fields are checked in projection tables below.
                # t3code apps/server/src/storageCleanup.ts:191-203, heldForLimitRecovery:
                # archived or explicitly settled threads are never recovery-held.
                recovery_held = (not p.get('archivedAt') and p.get('settledOverride') != 'settled'
                                 and bool(p.get('limitRecovery')))
                if (p.get("pinnedAt") or not t["settled"] or
                    t["active"] or recovery_held):
                    raise ValueError("binding unsettled, active, pending or recovery-held")
            db = os.environ.get("WORKTREE_GC_T3_SNAPSHOT") or os.environ.get("WORKTREE_GC_T3_DB", os.path.expanduser("~/.t3/userdata/statev2.sqlite"))
            with sqlite3.connect("file:" + quote(os.path.abspath(db), safe="/") + "?mode=ro", uri=True, timeout=3) as conn:
                for (project_root,) in conn.execute("SELECT workspace_root FROM projection_projects"):
                    real = os.path.realpath(project_root)
                    if real == args[0] or real.startswith(args[0] + os.sep):
                        raise ValueError("contains a T3 project checkout")
                for t in threads:
                    # Missing tables/columns are errors, never permission to remove.
                    for table, condition in PENDING:
                        if conn.execute("SELECT 1 FROM orchestration_v2_projection_" + table +
                                        " WHERE thread_id=? AND (status IS NULL OR " + condition + ") LIMIT 1", (t["id"],)).fetchone():
                            raise ValueError("pending or active " + table)
                    if conn.execute("SELECT 1 FROM scheduled_tasks WHERE thread_id=? AND (enabled IS NULL OR enabled!=0)", (t["id"],)).fetchone():
                        raise ValueError("enabled scheduled task")
                    # Settlement and thread updates must predate the inactivity window too.
                    p = t["payload"]
                    for field in (("settledAt", "archivedAt", "updatedAt", "snoozedUntil")
                                  if command == "t3-finished" else ()):
                        value = p.get(field)
                        if value and time.time() - datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(datetime.timezone.utc).timestamp() <= 24 * 3600:
                            raise ValueError("recent or future thread activity")
        elif command == "live-symlink":
            sys.exit(3 if live_symlink(args[0]) else 0)
        elif command == "t3-summary":
            with open(args[0], "a") as out:
                out.write(json.dumps(dict(kind="t3-managed", repo=args[1], count=int(args[2]))) + "\n")
        elif command == "t3":
            live = [{k: v for k, v in t.items() if k != "payload"}
                    for t in t3_threads(args[0]) if not t["settled"] or t["active"]]
            if live:
                print("T3 binding live: " + json.dumps(live))
            sys.exit(3 if live else 0)
        elif command == "pins":
            for line in Path(args[0]).read_text().splitlines():
                pin = line.strip().rstrip("/") or "/"
                if not line.strip() or pin.startswith("#"):
                    continue
                print(pin)
                expanded = os.path.expanduser(pin)
                print(os.path.realpath(expanded) if os.path.exists(expanded) else expanded)
        elif command == "add":
            add_report(*args)
        elif command == "finish":
            finish_report(*args)
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as error:
        print(f"worktree-gc state: {error}", file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(error.stderr, file=sys.stderr)
        sys.exit(1)
