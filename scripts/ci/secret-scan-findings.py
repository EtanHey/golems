"""Report offline findings without exposing scanner values or exception digests."""

import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path


def unique_fields(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError
    return dict(pairs)


def load_exceptions():
    source = Path("scripts/ci/secret-scan-exceptions.json")
    if source.is_symlink() or not source.is_file():
        raise ValueError
    rows = json.loads(source.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    if not isinstance(rows, list):
        raise ValueError
    keys = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"detector", "path", "sha256"}:
            raise ValueError
        if not all(isinstance(v, str) and v.strip() and v.isprintable() for v in row.values()):
            raise ValueError
        path = row["path"]
        if any(part in ("", ".", "..") for part in path.split("/")):
            raise ValueError
        if not re.fullmatch("[0-9a-f]{64}", row["sha256"]):
            raise ValueError
        keys.add((row["detector"], path, row["sha256"]))
    if len(keys) != len(rows):
        raise ValueError
    return keys


def escape(text):
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def report(scope, reports):
    exceptions = load_exceptions()
    used = set()
    total = 0
    for filename in reports:
        counts = Counter()
        findings = 0
        with open(filename, encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                if row.get("Verified") is not False or row.get("VerificationError"):
                    raise ValueError
                data = row["SourceMetadata"]["Data"]
                src = data.get("Git") or data["Filesystem"]
                path = src["file"]
                if "Filesystem" in data and Path(path).is_absolute():
                    path = str(Path(path).relative_to(Path.cwd()))
                detector = row["DetectorName"]
                # Raw may be just an ID. RawV2 includes the paired secret.
                value = row.get("RawV2") or row["Raw"]
                if not isinstance(value, str) or not value:
                    raise ValueError
                key = (detector, path, hashlib.sha256(value.encode()).hexdigest())
                if key in exceptions:
                    used.add(key)
                    counts[detector, path] += 1
                    continue
                findings += 1
                file = escape(path).replace(",", "%2C").replace(":", "%3A")
                at = f" at commit {escape(src['commit'][:12])}" if src.get("commit") else ""
                print(f"::error file={file},line={int(src.get('line', 1))}::Secret Scanning: "
                      f"{escape(detector)} match (unverified){at}. Review it without testing it. "
                      "If real, revoke and rotate it. Removal alone leaves it in history.")
        label = Path(filename).stem
        for (detector, path), count in sorted(counts.items()):
            print(f"Secret Scanning ({label}): excepted {count} {escape(detector)} in {escape(path)}")
        print(f"Secret Scanning ({label}): {findings} finding(s), {sum(counts.values())} excepted")
        total += findings
    if scope == "full":
        for detector, path, _ in sorted(exceptions - used):
            print(f"::notice::Unused Secret Scanning exception for {escape(detector)} in {escape(path)}")
    return int(total > 0)


if __name__ == "__main__":
    try:
        sys.exit(report(sys.argv[1], sys.argv[2:]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        # Parser errors can include the matched text. Never echo them.
        print("::error::Secret Scanning: cannot read valid exceptions or offline findings")
        sys.exit(2)
