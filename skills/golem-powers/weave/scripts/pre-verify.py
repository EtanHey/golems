#!/usr/bin/env python3
"""Mechanical citation checks; QUOTE_OK is never a causal/attribution verdict.

pr may be {url, state, mergedAt?}, or a URL with a separate pr_state field.
A PR without an expected state is UNCHECKED. gh failures stay UNCHECKED.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys


def decoded_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from decoded_strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from decoded_strings(child)


def quote_in_range(quote, lines):
    if not isinstance(quote, str) or not quote:
        return False
    if quote in ''.join(lines):
        return True
    for line in lines:
        try:
            if any(quote in value for value in decoded_strings(json.loads(line))):
                return True
        except ValueError:
            pass  # non-JSON sources retain literal matching
    return False


def verify(row, base, lookup):
    checks = {}
    try:
        start, end = row["line_start"], row["line_end"]
        if type(start) is not int or type(end) is not int or not 1 <= start <= end:
            raise ValueError("invalid range")
        source = Path(row["source_path"])
        with (source if source.is_absolute() else base / source).open(newline="") as handle:
            lines = handle.read().splitlines(keepends=True)
        if end > len(lines):
            raise ValueError("range outside source")
    except (KeyError, TypeError, ValueError):
        return dict(id=row.get("id"), verdict="RANGE_INVALID", checks={"range": "RANGE_INVALID"})
    except OSError:
        return dict(id=row.get("id"), verdict="UNCHECKED", checks={"source": "UNCHECKED"})
    quote = row.get("quote")
    checks["quote"] = "QUOTE_OK" if quote_in_range(quote, lines[start-1:end]) else "QUOTE_MISSING"
    if row.get("ts") is not None:
        # The timestamp belongs to the first cited raw record, not a nearby line.
        checks["timestamp"] = "QUOTE_OK" if isinstance(row["ts"], str) and row["ts"] and row["ts"] in lines[start-1] else "QUOTE_MISSING"
    if row.get("pr"):
        pr = row["pr"]
        ref = pr.get("url") if isinstance(pr, dict) else pr
        expected = pr.get("state") if isinstance(pr, dict) else row.get("pr_state")
        if not isinstance(ref, str) or not isinstance(expected, str):
            checks["pr"] = "UNCHECKED"
        else:
            actual = lookup(ref)
            if actual is None:
                checks["pr"] = "UNCHECKED"
            else:
                matches = actual.get("state", "").upper() == expected.upper()
                if isinstance(pr, dict) and "mergedAt" in pr:
                    matches &= actual.get("mergedAt") == pr["mergedAt"]
                if expected.upper() == "MERGED":
                    matches &= bool(actual.get("mergedAt"))
                checks["pr"] = "QUOTE_OK" if matches else "PR_MISMATCH"
    verdict = next((v for v in ("QUOTE_MISSING", "PR_MISMATCH", "UNCHECKED") if v in checks.values()), "QUOTE_OK")
    return dict(id=row.get("id"), verdict=verdict, checks=checks)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("findings", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--source-root", type=Path)
    p.add_argument("--pr-cache", type=Path, help="optional gh response cache; 5-minute TTL")
    args = p.parse_args()
    cache = json.loads(args.pr_cache.read_text()) if args.pr_cache and args.pr_cache.exists() else {}
    now = datetime.now(timezone.utc).timestamp()
    def lookup(ref):
        entry = cache.get(ref, {})
        if not 0 <= now - entry.get("checked_at", 0) < 300:
            try:
                result = subprocess.run(["gh", "pr", "view", ref, "--json", "state,mergedAt"],
                                        capture_output=True, text=True, timeout=30)
                value = json.loads(result.stdout) if result.returncode == 0 else None
                if not isinstance(value, dict) or value.get("state") not in {"OPEN", "CLOSED", "MERGED"}:
                    value = None
            except (OSError, ValueError, subprocess.TimeoutExpired):
                value = None
            entry = cache[ref] = dict(checked_at=now, value=value)
        return entry.get("value")
    rows = [json.loads(line) for line in args.findings.read_text().splitlines() if line.strip()]
    verdicts = [verify(row, args.source_root or args.findings.parent, lookup) for row in rows]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(''.join(json.dumps(row) + '\n' for row in verdicts))
    if args.pr_cache:
        args.pr_cache.parent.mkdir(parents=True, exist_ok=True)
        args.pr_cache.write_text(json.dumps(cache, indent=2) + '\n')
    print(json.dumps(dict(total=len(rows), quote_ok=sum(r["verdict"] == "QUOTE_OK" for r in verdicts))))
    return 0 if all(r["verdict"] == "QUOTE_OK" for r in verdicts) else 1


if __name__ == "__main__":
    sys.exit(main())
