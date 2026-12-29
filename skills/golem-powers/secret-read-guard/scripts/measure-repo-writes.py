#!/usr/bin/env python3
"""Measure the secret-in-repo write check against this repo's own files.

Every tracked text file is judged as if a Write tool were writing its current
content to its own path (inside this Git working tree). Prints how many would
be refused and, for each, the path and the rule only, never a matched value.

Usage: python3 scripts/measure-repo-writes.py [repo]
"""
import os
import subprocess
import sys
from pathlib import Path

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
sys.path[:0] = [str(HOOKS), str(HOOKS.parents[1] / "_shared")]

import secret_paths  # noqa: E402
import secret_write  # noqa: E402

MAX_BYTES = 4 * 1024 * 1024


def main(argv):
    repo = Path(argv[1] if len(argv) > 1 else HOOKS.parents[3]).resolve()
    home = os.path.normpath(os.path.expanduser("~"))
    files = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, check=True,
                           env={"PATH": os.environ.get("PATH", ""), "HOME": home}).stdout.decode().split("\0")
    secrets = secret_paths.load(home)
    checked, refused = 0, []
    for name in filter(None, files):
        path = repo / name
        if not path.is_file() or path.is_symlink():
            continue
        with path.open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES or b"\0" in data[:8192]:
            continue  # binary or past the hook's inspection cap
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        checked += 1
        reason = secret_write.judge_target(secrets, home, str(path), text)
        if reason:
            what = reason.split("; the target", 1)[0].removeprefix("it writes ")
            # The older value scan refuses provider formats in any tool input,
            # in a repo or not: those writes were refused before this check.
            before = secret_write.secret_values.find_value_kind(text) is not None
            refused.append((name, what, before))
    new = [item for item in refused if not item[2]]
    share = 100 * len(new) / checked if checked else 0
    print(f"checked={checked} refused={len(refused)} already_refused_by_value_scan={len(refused) - len(new)} "
          f"new={len(new)} ({share:.2f}%)")
    for name, what, before in refused:
        print(f"  {name}: {what}{' [value scan already refused]' if before else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
