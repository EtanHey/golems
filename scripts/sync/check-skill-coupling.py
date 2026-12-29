"""Check the archived skills at push time or an already prepared sync payload."""
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory


def offenders(root, allowlist_path):
    coupling = re.compile(r"/Users/[A-Za-z0-9._-]+|/opt/homebrew/bin/[A-Za-z0-9._-]+|~/Gits/[A-Za-z0-9._-]+")
    allowed = set()
    if allowlist_path.exists():
        for number, raw in enumerate(allowlist_path.read_text(encoding="utf-8").splitlines(), 1):
            if not raw or raw.startswith("#"):
                continue
            fields = raw.split("\t")
            if len(fields) != 3 or not all(fields):
                raise SystemExit(f"invalid coupling allowlist entry at {allowlist_path}:{number}")
            allowed.add((fields[0], fields[1]))

    for path in sorted((candidate for candidate in root.rglob("*") if candidate.is_file() and not candidate.is_symlink()), key=lambda item: item.as_posix()):
        relative = path.relative_to(root).as_posix()
        parts = relative.split("/")
        if "docs" in parts or Path(relative).name.startswith("README"):
            continue
        text = path.read_bytes().decode("utf-8", errors="ignore")
        for line_number, line in enumerate(text.splitlines(), 1):
            for match in coupling.finditer(line):
                token = match.group(0)
                if (relative, token) not in allowed:
                    yield f"{relative}:{line_number}:{token}: {line}"

    for link in sorted((path for path in root.rglob("*") if path.is_symlink()), key=lambda path: path.as_posix()):
        relative = link.relative_to(root).as_posix()
        target = os.readlink(link)
        if coupling.search(target):
            yield f"{relative}: symlink target is machine-coupled: {target}"
        try:
            resolved = link.resolve(strict=True)
        except (OSError, RuntimeError):
            yield f"{relative}: dangling or cyclic payload symlink: {target}"
            continue
        try:
            resolved.relative_to(root)
        except ValueError:
            yield f"{relative}: symlink escapes skills root: {target}"


def check_commit(commit):
    skills = 'skills/golem-powers'
    allowlist = 'scripts/sync/golems-sync-coupling-allowlist.tsv'
    with TemporaryDirectory() as directory:
        archive = subprocess.check_output(['git', 'archive', '--format=tar', commit, '--', skills, allowlist])
        subprocess.run(['tar', '-xf', '-', '-C', directory], input=archive, check=True)
        root = Path(directory).resolve()
        errors = list(offenders(root / skills, root / allowlist))
    if errors:
        files = {line.split(':', 1)[0] for line in errors}
        print(f'ERROR: machine-coupled payload refused: {len(errors)} occurrence(s) across {len(files)} file(s)', file=sys.stderr)
        for line in errors:
            print(f'  {line}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    if len(sys.argv) == 2:
        sys.exit(check_commit(sys.argv[1]))
    # Sync combines these lines with its transport checks before reporting.
    for error in offenders(Path(sys.argv[1]).resolve(), Path(sys.argv[2])):
        print(error)
