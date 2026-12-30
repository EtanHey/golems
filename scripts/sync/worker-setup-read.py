"""Read one Mac's Codex worker setup, read-only, and print it as JSON.

worker-setup.mjs sends this file to `python3 -I -` on both Macs (Python for tomllib).
Each part is {"value": ...} or {"unknown": "<reason>"}. A reason is our own text, never
an exception's: those can quote a value from the file. The settings go back whole,
because the comparison needs them; worker-setup.mjs prints them only through redact().
"""
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.parse import quote

HOME = Path.home()
T3 = HOME / ".t3/userdata"
THREADS = "orchestration_v2_projection_threads"


class Unclear(Exception):
    """Something read but not understood. Its text is ours and safe to print."""


def part(what, read):
    try:
        return {"value": read()}
    except Unclear as error:
        return {"unknown": str(error)}
    except Exception:
        return {"unknown": f"{what} cannot be read"}


def settings():
    return json.loads((T3 / "settings.json").read_text())


def version(binary):
    banner = subprocess.run([os.path.expanduser(binary), "--version"], stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=20, check=True).stdout
    return re.search(r"(?<![\w.-])\d+\.\d[A-Za-z0-9.+-]*", banner)[0]  # only "1.2…"; without one it is an error


def toml_value(raw):
    """As Codex reads the right side of -c: TOML, or else plain text."""
    try:
        return tomllib.loads(f"v = {raw}")["v"]
    except tomllib.TOMLDecodeError:
        return raw


def loaded():
    """Servers and plugins that are on for codex-worker: config.toml, then its launchArgs."""
    worker = settings()["providerInstances"]["codex-worker"]
    if any(name in json.dumps(worker) for name in ("CODEX_HOME", "T3CODE_CODEX_LAUNCH_ARGS")) or worker["config"].get("homePath"):
        raise Unclear("codex-worker does not use the shared Codex home or launchArgs")
    table = tomllib.loads((HOME / ".codex/config.toml").read_text())
    args = shlex.split(worker["config"].get("launchArgs", ""))
    while args:
        if args.pop(0) not in ("-c", "--config") or not args or "=" not in args[0]:
            raise Unclear("codex-worker launchArgs has a part this check does not know")
        key, raw = args.pop(0).split("=", 1)
        *parents, last = key.strip().split(".")
        node = table
        for parent in parents:
            node = node.setdefault(parent, {})
        node[last] = toml_value(raw)
    on = {}
    for kind in ("mcp_servers", "plugins"):
        on[kind] = []
        for name, entry in table.get(kind, {}).items():
            if (kind, name) == ("plugins", "_default"):  # a default for all plugins, not a plugin
                continue
            enabled = entry.get("enabled", True)
            if not isinstance(enabled, bool):
                raise Unclear(f"an enabled value under {kind} is neither true nor false")
            if enabled:
                on[kind].append(name)
    return on


def full_setup():
    """[lead thread id or null, workers started in the last 24 hours on the instance codex]."""
    db = sqlite3.connect(f"file:{quote(str(T3 / 'statev2.sqlite'))}?mode=ro", uri=True, timeout=10)
    # A thread delegated from the other Mac names its lead in delegatedFrom.
    workers = f"""{THREADS} WHERE provider_instance_id = 'codex'
        AND (json_extract(payload_json, '$.lineage.relationshipToParent') = 'subagent'
             OR json_type(payload_json, '$.delegatedFrom') = 'object')"""
    if db.execute(f"SELECT 1 FROM {workers} AND (typeof(created_at) <> 'text' OR julianday(created_at) IS NULL) LIMIT 1").fetchone():
        raise Unclear("the thread list has a start time this check cannot read")
    return db.execute(f"""
        SELECT coalesce(json_extract(payload_json, '$.lineage.parentThreadId'),
                        json_extract(payload_json, '$.delegatedFrom.threadId')) AS lead, count(*)
        FROM {workers} AND julianday(created_at) BETWEEN julianday('now', '-1 day') AND julianday('now')
        GROUP BY lead ORDER BY count(*) DESC, lead""").fetchall()


print(json.dumps({
    "settings": part("T3 settings", settings),
    "versions": {binary: part(f"the version of {binary}", lambda: version(binary)) for binary in sys.argv[1:]},
    "loaded": part("codex-worker's setup", loaded),
    "fullSetup": part("the thread list", full_setup),
}))
