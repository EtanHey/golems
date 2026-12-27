"""Warm imports for hook subprocesses in the current CI checkout."""
import compileall
from pathlib import Path
import py_compile
import time
import warnings

start = time.monotonic()
compiled = skipped = 0
# Some fixtures deliberately contain invalid Python. Leave diagnosis to tests.
with warnings.catch_warnings():
    warnings.simplefilter("ignore", SyntaxWarning)
    for root in ("skills/golem-powers", "scripts/hooks"):
        for source in Path(root).rglob("*.py"):
            if source.is_symlink() or not source.is_file():
                continue
            if compileall.compile_file(source, quiet=2, force=True,
                                       invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH):
                compiled += 1
            else:
                skipped += 1
print(f"Guard cache: {compiled} files compiled, {skipped} skipped in {time.monotonic() - start:.2f}s")
