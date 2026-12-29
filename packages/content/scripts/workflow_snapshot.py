"""Local snapshot protocol shared by the two n8n transfer commands."""

import fcntl
import json
import locale
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

MANIFEST = ".workflow-list"
FORMAT = "workflow-snapshot-v1"


def refuse(message):
    sys.exit(" ".join(message.splitlines()) + ".")


def request(url, body=None, count=0):
    args = ["curl", "-s", "-w", "\n%{http_code}", "-H", "Content-Type: application/json", url]
    if body is not None:
        args.extend(["-o", os.devnull, "-d", "@-"])
    try:
        result = subprocess.run(args, input=body, capture_output=True)
    except FileNotFoundError:
        refuse("Make curl available on PATH before running the workflow scripts")
    payload, _, code = result.stdout.rpartition(b"\n")
    if result.returncode or not re.fullmatch(rb"2[0-9]{2}", code):
        reason = "connection error" if result.returncode else f"HTTP {code.decode()}"
        if body is None:
            refuse(f"Workflow request failed ({reason}) — check the n8n URL and access before retrying")
        refuse(f"Restore failed ({reason}) after {count} workflows — check accepted imports before retrying")
    return payload


def fetch(endpoint):
    url, seen, workflows = endpoint, set(), []
    while True:
        page = json.loads(request(url))
        if not isinstance(page, dict) or not isinstance(page.get("data"), list):
            refuse("Check that the n8n endpoint returns a workflow list in data")
        workflows.extend(page["data"])
        cursor = page.get("nextCursor")
        if cursor in (None, ""):
            return workflows
        if not isinstance(cursor, str) or cursor in seen:
            refuse("Fix the invalid or repeated nextCursor in the n8n response before retrying")
        seen.add(cursor)
        url = endpoint + "?" + urlencode({"cursor": cursor})


def check_name(name):
    if (not isinstance(name, str) or name.startswith(".") or not name.endswith(".json")
            or "/" in name or "\0" in name):
        refuse("Use a visible JSON filename without directory components for each workflow")
    return name


def export_name(row):
    if not isinstance(row, dict) or not isinstance(row.get("name", ""), str):
        refuse("Supply each workflow as a JSON object with a text name")
    slug = re.sub(r"[^a-zA-Z0-9_-]", "_", row.get("name", "untitled").lower())
    return check_name(f"{row.get('id', 'unknown')}_{slug}.json")


def updated_at(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        return stamp if stamp.tzinfo else None
    except ValueError:
        return None


def select(files, embedded=False):
    """Validate the whole capture, then keep the newest per ID in glob order."""
    groups = {}
    for name, item in files.items():
        if (not isinstance(item, dict) or not isinstance(item.get("body"), str)
                or type(item.get("mtime_ns")) is not int):
            refuse("Recover .workflow-list from a complete backup to replace invalid snapshot data")
        workflow = json.loads(item["body"])
        if not isinstance(workflow, dict) or (embedded and name != export_name(workflow)):
            refuse(f"Recover the invalid workflow {name} from a complete backup")
        workflow_id = workflow.get("id")
        key = ("file", name) if workflow_id is None else ("id", str(workflow_id))
        groups.setdefault(key, []).append((updated_at(workflow.get("updatedAt")), item["mtime_ns"], name,
                                           workflow.get("name", "unknown")))

    selected = {}
    for exports in groups.values():
        field = 0 if all(row[0] is not None for row in exports) else 1
        newest = max(row[field] for row in exports)
        winners = [row for row in exports if row[field] == newest]
        if len(winners) != 1:
            refuse("Resolve the timestamp tie by keeping one newest export for each workflow ID")
        _, _, name, title = winners[0]
        selected[name] = (title, files[name]["body"].encode("utf-8"))
    return [selected[name] for name in sorted(selected, key=locale.strxfrm)]


@contextmanager
def locked(directory, mode):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, mode)
        yield fd
    finally:
        os.close(fd)


def capture(directory):
    with locked(directory, fcntl.LOCK_SH):
        manifest = directory / MANIFEST
        if os.path.lexists(manifest):
            names = json.loads(manifest.read_bytes())
            if (isinstance(names, dict) and names.get("format") == FORMAT
                    and isinstance(names.get("files"), dict)):
                return select(names["files"], embedded=True)
            if not isinstance(names, list):
                refuse("Recover the invalid .workflow-list from a complete backup")
        else:
            print("Warning: no workflow list found, restoring legacy exports", file=sys.stderr)
            names = [p.name for p in directory.glob("*.json") if not p.name.startswith(".") and p.is_file()]
        files = {}
        for name in sorted(set(map(check_name, names)), key=locale.strxfrm):
            path = directory / name
            if not path.is_file():
                refuse(f"Missing workflow export from backup list ({name}) — recover it from the same backup as .workflow-list")
            with path.open("rb") as source:
                files[name] = {"body": source.read().decode("utf-8"),
                               "mtime_ns": os.fstat(source.fileno()).st_mtime_ns}
        return select(files)


def restore(endpoint, directory):
    count = 0
    for title, body in capture(directory):
        print(f"  Importing: {title}", flush=True)
        request(endpoint, body, count)
        count += 1
    print(f"Restored {count} workflows")


def write_stage(path, text):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        refuse(f"Rename the workflows that produce the same export filename {path.name} before retrying")
    with os.fdopen(fd, "wb") as out:
        out.write(text.encode("utf-8"))
        out.flush()
        os.fsync(fd)
    return path.stat().st_mtime_ns


def publish(directory, workflows):
    directory.mkdir(parents=True, exist_ok=True)
    files, committed = {}, False
    try:
        with locked(directory, fcntl.LOCK_EX) as fd, \
                TemporaryDirectory(dir=directory, prefix=".workflow-stage-") as folder:
            work = Path(folder)
            for row in workflows:
                name = export_name(row)
                body = json.dumps(row, indent=2, allow_nan=False)
                files[name] = {"body": body, "mtime_ns": write_stage(work / name, body)}
            for name in [MANIFEST, *files]:
                path = directory / name
                if path.is_symlink() or (path.exists() and not path.is_file()):
                    refuse(f"Move the non-regular entry {name} out of the export folder before retrying")
            select(files)
            write_stage(work / ".list", json.dumps(list(files)))
            write_stage(work / ".commit", json.dumps({"format": FORMAT, "files": files}))
            # This object is the entire commit, even if no flat files are installed.
            os.replace(work / ".commit", directory / MANIFEST)
            committed = True
            os.fsync(fd)
            for name in files:
                os.replace(work / name, directory / name)
            os.fsync(fd)
            os.replace(work / ".list", directory / MANIFEST)
            os.fsync(fd)
    except OSError as error:
        if committed:
            refuse(f"Snapshot committed but installation or sync failed ({error}) — keep .workflow-list and retry backup")
        raise
    for name in files:
        print(f"  Saved: {name}")
    print(f"\nBacked up {len(files)} workflows to {directory}/")


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] not in ("backup", "restore"):
        refuse("Run the backup or restore script")
    action, endpoint, folder = sys.argv[1:]
    try:
        locale.setlocale(locale.LC_COLLATE, "")
        if action == "backup":
            publish(Path(folder), fetch(endpoint))
        else:
            restore(endpoint, Path(folder))
    except locale.Error:
        refuse("Choose an available locale for filename ordering and retry")
    except ValueError:
        source = "the n8n response" if action == "backup" else ".workflow-list and the listed exports"
        refuse(f"Check {source} for invalid JSON before retrying")
    except OSError as error:
        refuse(f"Workflow {action} failed ({error}) — check the path, permissions and space before retrying")
