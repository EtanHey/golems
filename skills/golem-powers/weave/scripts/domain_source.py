"""Read inventory copies without materializing uncompressed session files."""
import gzip
import hashlib
import json
import os
import stat
import zlib
from contextlib import nullcontext
from pathlib import Path

# Match the inventory's default record bound. Refuse oversized archives instead
# of treating a prefix as a complete session.
MAX_RECORD_BYTES = 32 * 1024 * 1024
MAX_SOURCE_BYTES = 1024 * 1024 * 1024


def _reject_constant(_):
    raise ValueError("non-JSON number")


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def session_copy(session):
    """Resolve the selected physical copy, including its discovery-time digest."""
    src = session["src"]
    if "copies" not in session and src.endswith(".jsonl"):
        # Window discovery stores plain-file mtimes at whole-second precision.
        mtime = Path(src).stat().st_mtime
        if int(mtime) != session["mtime"]:
            raise ValueError("session source changed")
        return dict(session, mtime=mtime)
    matches = [c for c in session.get("copies", [])
               if c["src"] == src and c["source_id"] == session["source_id"]]
    if len(matches) != 1:
        raise ValueError("missing or ambiguous session source")
    expected = session.get("decoded_sha256")
    if src.endswith(".gz") and not expected:
        raise ValueError("missing decoded source digest; repeat discovery")
    return dict(matches[0], decoded_sha256=expected)


def decoded_lines(copy):
    """Yield exact JSONL bytes, including line endings. Exhaust to check the trailer."""
    path = Path(copy["src"])
    if not path.is_absolute() or not path.name.endswith((".jsonl", ".jsonl.gz")):
        raise ValueError("unsupported domain source")
    expected = copy.get("decoded_sha256")
    digest = hashlib.sha256() if expected is not None else None
    try:
        before = path.lstat()
        if (not stat.S_ISREG(before.st_mode) or path.resolve(strict=True) != path or
                before.st_size != copy["size"] or before.st_mtime != copy["mtime"]):
            raise ValueError("domain source changed")
        if before.st_size > MAX_SOURCE_BYTES:
            raise ValueError("domain source too large")
        with path.open("rb") as raw:
            if _identity(os.fstat(raw.fileno())) != _identity(before):
                raise ValueError("domain source replaced")
            stream = gzip.GzipFile(fileobj=raw, mode="rb") if path.suffix == ".gz" else nullcontext(raw)
            with stream as source:
                total = 0
                while True:
                    line = source.readline(min(MAX_RECORD_BYTES, MAX_SOURCE_BYTES - total) + 1)
                    if not line:
                        break
                    total += len(line)
                    if len(line) > MAX_RECORD_BYTES or total > MAX_SOURCE_BYTES:
                        raise ValueError("decoded domain source exceeds limits")
                    try:
                        if not isinstance(json.loads(line.decode("utf-8"), parse_constant=_reject_constant), dict):
                            raise ValueError
                    except (ValueError, RecursionError):
                        raise ValueError("invalid domain JSONL record") from None
                    if digest is not None:
                        digest.update(line)
                    yield line
                if not total:
                    raise ValueError("empty domain source")
        if _identity(path.lstat()) != _identity(before):
            raise ValueError("domain source changed during import")
        if digest is not None and digest.hexdigest() != expected:
            raise ValueError("decoded source digest mismatch")
    except (OSError, EOFError, zlib.error):
        raise ValueError("unreadable or corrupt domain source") from None


def select_copy(copies):
    """Collapse exact mirrors only. Reconciliation of different ranges is separate."""
    if not copies or any(not isinstance(c["src"], str) for c in copies):
        raise ValueError("invalid domain source")
    if len({c["src"] for c in copies}) != len(copies):
        raise ValueError("duplicate domain source")
    if len(copies) == 1 and copies[0]["src"].endswith(".jsonl"):
        # Plain live sources can have an explicitly reported open tail.
        return copies[0], copies[0]["size"], None
    fingerprints = set()
    for copy in copies:
        digest = hashlib.sha256()
        size = 0
        for line in decoded_lines(copy):
            size += len(line)
            digest.update(line)
        fingerprints.add((size, digest.hexdigest()))
    if len(fingerprints) != 1:
        raise ValueError("ambiguous domain copies require range reconciliation")
    primary = min(copies, key=lambda c: (c["src"].endswith(".gz"), c["src"]))
    decoded_size, decoded_sha256 = fingerprints.pop()
    return primary, decoded_size, decoded_sha256
