"""Warm imports for hook subprocesses in the current CI checkout."""
import compileall
import json
from pathlib import Path
import py_compile
import time
import warnings

start = time.monotonic()
roots = {Path("skills/golem-powers/_shared"), Path("scripts/hooks")}
# Match install-hooks.mjs importDirs across hosts. Older bases may lack a manifest.
manifest = Path("scripts/hooks/manifest.json")
if manifest.is_file():
    for entries in json.loads(manifest.read_text())["hosts"].values():
        for entry in entries:
            if entry["kind"] == "golems" and "golems-fail-open.py" in entry.get("command", ""):
                source = Path(entry["source"])
                roots.add(source.parent if source.suffix == ".py" else source)

compiled = skipped = 0
# Some fixtures deliberately contain invalid Python. Leave diagnosis to tests.
with warnings.catch_warnings():
    warnings.simplefilter("ignore", SyntaxWarning)
    for root in sorted(roots):
        for source in root.rglob("*.py"):
            if source.is_symlink() or not source.is_file():
                continue
            if compileall.compile_file(source, quiet=2, force=True,
                                       invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH):
                compiled += 1
            else:
                skipped += 1
print(f"Guard cache: {compiled} files compiled, {skipped} skipped in {time.monotonic() - start:.2f}s")
