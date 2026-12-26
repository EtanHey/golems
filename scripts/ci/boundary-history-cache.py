"""Carry pre-baseline findings between two full indexes in one history lane."""

import hashlib
import sys
from pathlib import Path


def digest(commit, entries, rules, findings):
    return hashlib.sha256(b"\0".join((commit.encode(), entries, rules, findings))).hexdigest()


def prepare(previous, expected, current, scratch):
    entries = Path(current + ".entries").read_bytes()
    # These are the effective checkout rules, including the exact path exceptions.
    rules = b"\0".join((scratch / name).read_bytes() for name in (
        "allowlist.txt", "patterns.tsv", "allowed-patterns.tsv", "indexed-rules.tsv",
        "relocate-patterns.txt",
    ))
    Path(current + ".rules").write_bytes(rules)
    if not previous:
        return
    old = Path(previous + ".entries").read_bytes()
    old_rules = Path(previous + ".rules").read_bytes()
    raw = Path(previous + ".raw").read_bytes()
    if digest(expected, old, old_rules, raw) != Path(previous + ".seal").read_text():
        raise ValueError("invalid history carry")
    # Diagnostics and symlink exclusions are line oriented. Never split a
    # finding into paths when either index contains a newline in a name.
    if rules != old_rules or b"\n" in old or b"\n" in entries:
        return
    prior = set(old.split(b"\0"))
    same = set()
    with (scratch / "delta").open("wb") as delta:
        for entry in entries.split(b"\0"):
            if not entry:
                continue
            if entry in prior:
                same.add(entry.split(b"\t", 1)[1])
            else:
                delta.write(entry + b"\0")
    with (scratch / "violations.txt").open("wb") as carried:
        for line in raw.split(b"\n"):
            if line and line.split(b"] ", 1)[1] in same:
                carried.write(line + b"\n")


if __name__ == "__main__":
    action, prefix, sha, *args = sys.argv[1:]
    if action == "prepare":
        prepare(prefix, sha, args[0], Path(args[1]))
    elif action == "seal":
        data = [Path(prefix + suffix).read_bytes() for suffix in (".entries", ".rules", ".raw")]
        Path(prefix + ".seal").write_text(digest(sha, *data))
    else:
        raise ValueError("unknown history cache operation")
