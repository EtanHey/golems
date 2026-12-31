"""Nightly only. The wrapper's instance lock serializes repository transactions."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time


def now():
    return int(os.environ.get("WORKTREE_GC_NOTICE_NOW", time.time()))


def read_record(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise ValueError("unsafe or unreadable notice state")
        data = json.load(stream)
    if data["repo"] != str(repo):
        raise ValueError("wrong repository in notice record")
    return data


def read_state(path):
    data = read_record(path)
    if not isinstance(data["entries"], dict):
        raise ValueError("invalid notice state")
    return data


def queued_removals():
    # Only completed removal descriptions live here. They never enter the gate's entries.
    if not os.path.lexists(queue):
        return []
    details = read_record(queue)["removed"]
    if not isinstance(details, list) or not all(isinstance(detail, str) for detail in details):
        raise ValueError("invalid removal notice queue")
    return details


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=root, mode="w", delete=False) as out:
        json.dump(data, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


def begin():
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("unsafe notice directory")
    root.chmod(0o700)
    if os.path.lexists(pending):
        # An interrupted transaction never conveys permission to remove.
        os.replace(pending, state.with_suffix(".interrupted"))
        if os.path.lexists(state):
            os.replace(state, state.with_suffix(".previous"))
        raise ValueError("interrupted notice transaction, retry next night")
    data = {"repo": str(repo), "entries": {}}
    if os.path.lexists(state):
        data = read_state(state)
        if set(data) != {"repo", "entries"}:
            raise ValueError("incomplete notice state")
        for path, entry in data["entries"].items():
            if (not os.path.isabs(path) or type(entry["posted"]) is not int
                    or entry["posted"] <= 0 or not re.fullmatch("[0-9a-f]{64}", entry["identity"])):
                raise ValueError("invalid notice entry")
    data.update(new={}, retries=len(queued_removals()))
    save(pending, data)


def delivery():
    config = json.loads(settings.read_text())
    tag = config["leads"].get(repo.name, config["default"])
    inbox = Path(config["inbox"])
    if not inbox.is_absolute() or not re.fullmatch(r"@[^\s]+", tag):
        raise ValueError("invalid notification inbox or tag")
    return inbox, tag, config.get("create") is True


def check_or_append(inbox, create, text=None):
    # "create": an outbox that a carrier takes away, so it may have to be made again.
    making = os.O_CREAT | os.O_NOFOLLOW if create else 0
    fd = os.open(inbox, os.O_WRONLY | os.O_APPEND | os.O_NONBLOCK | making, 0o644)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o222:
            raise ValueError("inbox is not a writable regular file")
        if text is None:
            return
        raw = text.encode()
        if os.write(fd, raw) != len(raw):
            raise OSError("short inbox write")
        os.fsync(fd)
        # Carried away between open and write: its copy may lack these lines, so nobody was told.
        if not os.path.samestat(info, os.stat(inbox)):
            raise OSError("inbox was replaced during the write")
    finally:
        os.close(fd)


def identity(admin, head):
    info = os.stat(admin, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("invalid Git admin folder")
    # On systems without birthtime use Git's write-once creation marker.
    birth = getattr(info, "st_birthtime", None)
    if birth is None:
        birth = os.stat(Path(admin) / "commondir").st_mtime_ns
    key = [admin, info.st_dev, info.st_ino, birth, head]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()


def gate(path, branch, admin, head, phase):
    data = read_state(pending)
    key = identity(admin, head)
    old = data["entries"].get(path)
    if old and old["identity"] == key and os.path.lexists(settings):
        age = now() - old["posted"]
        if 20 * 3600 <= age <= 7 * 86400:
            if phase == "final":
                # Check append access without adding a line to the shared inbox.
                try:
                    inbox, _, create = delivery()
                    check_or_append(inbox, create)
                except Exception:
                    invalidate()
                    raise
            return
        if 0 <= age < 20 * 3600:
            data["new"][path] = old
            save(pending, data)
            print("notice less than 20 hours old")
            return
    data["new"][path] = dict(identity=key, branch=branch, head=head)
    save(pending, data)
    print("new notice required before removal")


def describe(path, branch, head):
    return f"{path} · {'detached' if branch == '(detached)' else branch} · {head[:12]}"


def invalidate():
    # A failed delivery invalidates even the previous batch.
    save(state, dict(repo=str(repo), entries={}))
    pending.unlink()


def finish(start, stop, only):
    data = read_state(pending)
    census = set(sys.stdin.read().splitlines())
    # Drop every visited entry by default, including silent skips and all KEEPs.
    entries = {p: row for p, row in data["entries"].items() if p in census and
               ((only and p != only) or p < start or (stop and p >= stop))}
    fresh = {}
    for path, row in data["new"].items():
        if "posted" in row:
            entries[path] = row
        else:
            fresh[path] = row
    removed = queued_removals()
    if (fresh or removed) and not os.path.lexists(settings):
        # Nobody was told, so nothing gains permission. Unvisited notices and undelivered removals stay.
        print(f"NOTICE-SKIPPED {repo}: no {settings}, so {len(fresh)} worktrees stay without a notice")
        save(state, dict(repo=str(repo), entries=entries))
        return pending.unlink()
    if fresh or removed:
        inbox, tag, create = delivery()
        os.environ["TZ"] = "Asia/Jerusalem"
        time.tzset()
        stamp = time.strftime("%H:%M IST %a %d %b", time.localtime(now()))
        retries = data["retries"]
        lines = [f"### worktree-gc -> {tag} ({stamp}) {repo.name}: "
                 f"{len(fresh)} worktrees go tomorrow, {len(removed) - retries} removed today"]
        if retries:
            lines[0] += f", {retries} removed earlier"
        for path, row in fresh.items():
            lines.append("- Tomorrow · " + describe(path, row["branch"], row["head"]))
        for detail in removed:
            lines.append(f"- Removed · {detail}")
        lines.append("For .worktrees/ use golems-keep.json in the worktree Git admin directory. "
                     'For T3 use git worktree lock --reason "why" <path>.')
        check_or_append(inbox, create, "\n" + "\n".join(lines) + "\n")
        posted = now()
        for path, row in fresh.items():
            entries[path] = dict(identity=row["identity"], posted=posted)
    if os.path.lexists(queue):
        try:
            queue.unlink()
        except OSError:
            # The append already succeeded. Atomically acknowledge the batch
            # and leave only cleanup to retry, even with an empty census.
            if removed:
                save(queue, dict(repo=str(repo), removed=[]))
            raise
    save(state, dict(repo=str(repo), entries=entries))
    pending.unlink()


if __name__ == "__main__":
    action, repository, *args = sys.argv[1:]
    repo = Path(repository)
    root = Path(os.environ.get("WORKTREE_GC_NOTICE_DIR",
                               Path.home() / ".local/state/golems/worktree-gc"))
    state = root / ("notice-" + hashlib.sha256(os.fsencode(repo)).hexdigest() + ".json")
    pending = state.with_suffix(".json.pending")
    queue = state.with_suffix(".removed")
    settings = Path.home() / ".config/golems/worktree-gc-notify.json"
    try:
        if action == "begin":
            begin()
        elif action == "gate":
            gate(*args)
        elif action == "queue-removed":
            path, branch, head, archive = args
            read_state(pending)
            removed = queued_removals()
            removed.append(describe(path, branch, head) + " · " + archive)
            save(queue, dict(repo=str(repo), removed=removed))
        elif action == "finish":
            try:
                finish(*args)
            except Exception:
                invalidate()
                raise
        else:
            raise ValueError("unknown notice operation")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        sys.exit(f"worktree-gc notice {action}: {error}")
