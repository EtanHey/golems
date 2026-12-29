"""Local snapshot protocol shared by the two n8n transfer commands."""

import fcntl
import json
import locale
import os
import re
import stat
import subprocess
import sys
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path
from unicodedata import normalize
from urllib.parse import urlencode
from uuid import uuid4


MANIFEST = ".workflow-list"
FORMAT = "workflow-snapshot-v1"


def fetch(endpoint):
    url, seen, workflows = endpoint, set(), []
    while True:
        page = subprocess.run(["curl", "-fsS", url, "-H", "Content-Type: application/json"],
                              stdout=subprocess.PIPE)
        if page.returncode:
            raise ValueError("Could not fetch workflow page")
        data = json.loads(page.stdout)
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise ValueError("Expected a workflow list")
        workflows.extend(data["data"])
        cursor = data.get("nextCursor")
        if cursor is None or cursor == "":
            return workflows
        if not isinstance(cursor, str) or cursor in seen:
            raise ValueError("Invalid or repeated workflow cursor")
        seen.add(cursor)
        url = endpoint + "?" + urlencode({"cursor": cursor})


def check_name(name):
    if (not isinstance(name, str) or name.startswith(".") or not name.endswith(".json")
            or "/" in name or "\0" in name):
        raise ValueError("Invalid workflow filename")


def export_name(row):
    if not isinstance(row, dict) or not isinstance(row.get("name", ""), str):
        raise ValueError("Invalid workflow")
    slug = re.sub(r"[^a-zA-Z0-9_-]", "_", row.get("name", "untitled").lower())
    name = f"{row.get('id', 'unknown')}_{slug}.json"
    check_name(name)
    return name


def updated_at(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        return stamp if stamp.tzinfo else None
    except ValueError:
        return None


def select(files):
    """Validate the whole capture, then keep the newest per ID in glob order."""
    groups = {}
    for name, item in files.items():
        workflow = json.loads(item["body"])
        if not isinstance(workflow, dict):
            raise ValueError(f"Invalid workflow in {name}")
        workflow_id = workflow.get("id")
        key = ("file", name) if workflow_id is None else ("id", str(workflow_id))
        groups.setdefault(key, []).append((updated_at(workflow.get("updatedAt")),
                                           item["mtime_ns"], name, workflow.get("name", "unknown")))

    selected = {}
    for exports in groups.values():
        field = 0 if all(row[0] is not None for row in exports) else 1
        newest = max(row[field] for row in exports)
        winners = [row for row in exports if row[field] == newest]
        if len(winners) != 1:
            raise ValueError("Cannot identify the newest export for a duplicate workflow ID")
        _, _, name, title = winners[0]
        selected[name] = (title, files[name]["body"].encode("utf-8"))
    return [selected[name] for name in sorted(selected, key=locale.strxfrm)]


def read_manifest(source):
    doc = json.load(source)
    if isinstance(doc, list):
        for name in doc:
            check_name(name)
        return doc
    if not (isinstance(doc, dict) and doc.get("format") == FORMAT
            and isinstance(doc.get("files"), dict)):
        raise ValueError("Invalid workflow list")
    for name, item in doc["files"].items():
        check_name(name)
        if (not isinstance(item, dict) or not isinstance(item.get("body"), str)
                or type(item.get("mtime_ns")) is not int or "before" not in item
                or name != export_name(json.loads(item["body"]))):
            raise ValueError("Invalid committed workflow snapshot")
        before = item["before"]
        if before is not None and not (isinstance(before, list) and len(before) == 5
                                       and all(type(part) is int for part in before)):
            raise ValueError("Invalid workflow destination identity")
    return doc


def capture_flat(directory, names):
    if names is None:
        names = [p.name for p in directory.glob("*.json") if not p.name.startswith(".") and p.is_file()]
    files = {}
    for name in sorted(set(names), key=locale.strxfrm):
        path = directory / name
        if not path.is_file():
            raise ValueError("Missing workflow export from backup list")
        with path.open("rb") as source:
            files[name] = {"body": source.read().decode("utf-8"),
                           "mtime_ns": os.fstat(source.fileno()).st_mtime_ns}
    return select(files)


def capture(directory):
    manifest = directory / MANIFEST
    for _ in range(5):
        try:
            handle = manifest.open("rb")
        except FileNotFoundError:
            if manifest.is_symlink():
                raise ValueError("Invalid workflow list")
            handle = None
        # Keep the descriptor open so its inode cannot be recycled during capture.
        with handle or nullcontext():
            doc = read_manifest(handle) if handle else None
            if isinstance(doc, dict):
                return select(doc["files"])
            try:
                selected = capture_flat(directory, doc)
            except (OSError, ValueError):
                if changed(manifest, handle):
                    continue
                raise
            if not changed(manifest, handle):
                if handle is None:
                    print("Warning: no workflow list found, restoring legacy exports", file=sys.stderr)
                return selected
    raise ValueError("Workflow list kept changing, retry restore")


def changed(manifest, handle):
    try:
        current = manifest.stat()
    except FileNotFoundError:
        return handle is not None
    return handle is None or not os.path.samestat(os.fstat(handle.fileno()), current)


def restore(endpoint, directory):
    count = 0
    for title, body in capture(directory):
        print(f"  Importing: {title}", flush=True)
        result = subprocess.run(["curl", "-sS", "-o", os.devnull, "-w", "%{http_code}",
                                 "-X", "POST", endpoint, "-H", "Content-Type: application/json",
                                 "-d", "@-"], input=body, stdout=subprocess.PIPE)
        if result.returncode:
            raise ValueError(f"Restore failed (connection error) after {count} workflows")
        code = result.stdout.decode()
        if not re.fullmatch("2[0-9]{2}", code):
            raise ValueError(f"Restore failed (HTTP {code}) after {count} workflows")
        count += 1
    print(f"Restored {count} workflows")


def identity(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Not a regular workflow destination: {path.name}")
    return [info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns]


def discard_stage(folder):
    """Reclaim only a private, marked workspace while holding the writer lock."""
    info = folder.lstat()
    marker = folder / ".owner"
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or not marker.is_file() or marker.is_symlink()):
        return
    try:
        receipt = json.loads(marker.read_bytes())
        if (not isinstance(receipt, dict) or receipt.get("stage") != folder.name
                or not isinstance(receipt.get("files"), list)):
            return
        for name in receipt["files"]:
            check_name(name)
    except ValueError:
        return
    names = {normalize("NFC", name) for name in receipt["files"]} | {".commit", ".list"}
    present = set(os.listdir(folder)) - {".owner"}
    if any(normalize("NFC", name) not in names for name in present):
        return
    for name in present:
        (folder / name).unlink()
    marker.unlink()
    folder.rmdir()


@contextmanager
def staging(directory, names):
    # Stage under the actual basenames. Exclusive creation also detects aliases
    # on case-insensitive filesystems before the manifest can change.
    folder = directory / (".workflow-stage-" + uuid4().hex)
    folder.mkdir(mode=0o700)
    marker = folder / ".owner"
    try:
        marker.write_text(json.dumps({"stage": folder.name, "files": list(names)}), encoding="utf-8")
    except OSError:
        marker.unlink(missing_ok=True)
        folder.rmdir()
        raise
    try:
        yield folder
    finally:
        discard_stage(folder)


def write_stage(path, text, mtime=None):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(text.encode("utf-8"))
        out.flush()
        if mtime is not None:
            os.utime(path, ns=(mtime, mtime))
        os.fsync(fd)
    return path.stat().st_mtime_ns


def install(directory, fd, files, *, committed):
    """Publish a new generation or resume an already committed one."""
    try:
        with staging(directory, files) as work:
            pending = []
            for name, item in files.items():
                target = directory / name
                current = identity(target)
                if committed and current != item["before"]:
                    if (current and current[-1] == item["mtime_ns"]
                            and target.read_bytes() == item["body"].encode("utf-8")):
                        continue
                    raise ValueError(f"Destination changed during recovery: {name}")
                stamp = write_stage(work / name, item["body"], item.get("mtime_ns"))
                if committed and stamp != item["mtime_ns"]:
                    raise ValueError(f"Cannot restore workflow file time: {name}")
                item.update(before=current, mtime_ns=stamp)
                pending.append(name)

            select(files)
            write_stage(work / ".list", json.dumps(list(files)))
            if not committed:
                write_stage(work / ".commit", json.dumps({"format": FORMAT, "files": files}))
                # The only commit point. All bytes are readable before any flat file changes.
                os.replace(work / ".commit", directory / MANIFEST)
                committed = True
            os.fsync(fd)
            for name in pending:
                os.replace(work / name, directory / name)
            os.fsync(fd)
            os.replace(work / ".list", directory / MANIFEST)
            os.fsync(fd)
    except (OSError, ValueError) as error:
        if not committed:
            raise
        raise ValueError(f"Workflow snapshot committed, finalization or sync incomplete: {error}") from error


def publish(directory, workflows):
    manifest = directory / MANIFEST
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        for path in directory.glob(".workflow-stage-*"):
            if re.fullmatch(r"\.workflow-stage-[0-9a-f]{32}", path.name):
                discard_stage(path)
        if identity(manifest) is not None:
            with manifest.open("rb") as source:
                previous = read_manifest(source)
            if isinstance(previous, dict):
                install(directory, fd, previous["files"], committed=True)

        files = {}
        for row in workflows:
            name = export_name(row)
            if name in files:
                raise ValueError(f"Duplicate workflow filename: {name}")
            files[name] = {"body": json.dumps(row, indent=2, allow_nan=False)}
        install(directory, fd, files, committed=False)
    finally:
        os.close(fd)
    for name in files:
        print(f"  Saved: {name}")
    print(f"\nBacked up {len(files)} workflows to {directory}/")


if __name__ == "__main__":
    action, endpoint, folder = sys.argv[1:]
    try:
        locale.setlocale(locale.LC_COLLATE, "")
        if action == "backup":
            publish(Path(folder), fetch(endpoint))
        elif action == "restore":
            restore(endpoint, Path(folder))
        else:
            sys.exit("Expected backup or restore")
    except (ValueError, OSError) as error:
        sys.exit(str(error))
