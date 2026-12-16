#!/usr/bin/env python3
"""Check masked text with a trusted local scanner installation. Exit 0 admits.

Example: python3 privacy_gate.py --root /local/scanners --tools core
    --extra-tools extra --index local/index.json --audience editors draft.txt

Supply the scanner directories and the index relative to the installation root.
Only use trusted scanner code. Pass adjacent joined views as additional files.
Keep the JSON receipt locally and compare the ordered digests again before use.
The caller owns redaction, installation parity and delivery.
"""

import argparse
import ast
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def clean_reports(count):
    """The entire expected clean response for each external count interface."""
    residuals = dict.fromkeys(("split-tail", "split-head", "your-prefix", "deep-json"), 0)
    gaps = dict.fromkeys(("url-cred", "bare-secret", "livekit-alpha", "jwt-short", "cli-flag"), 0)
    return {
        "redact-secrets": "total 0 mode scan",
        "redact-gaps": dict(mode="count", files_scanned=count, files_with_hits=0,
                            totals=gaps, total=0),
        "livekit-ids": dict(mode="count", files_with_hits=0, ids_total=0,
                            ids_distinct=0, secret_mentions=0),
        "redact-email": dict(mode="count", files_scanned=count, files_with_hits=0,
                             total=0, distinct=0),
        "residual-count": dict(chunks_scanned=count, matches=residuals,
                               chunks_with_matches=residuals, split_pairs_chunks=0),
        "shapes": dict(mode="count", shapes=0, files=count, by_shape={}, hits={}),
        "hotvals": dict(hot_values=0, files_with_hits=0, by_kind={}),
    }


def require(condition):
    if not condition:
        raise ValueError("gate blocked")


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def verify(name, output, expected):
    require(output.endswith(b"\n") and len(output.splitlines()) == 1)
    line = output.decode("utf-8").rstrip("\n")
    if name == "redact-secrets":
        require(line == expected)
        return {"total": 0, "mode": "scan"}
    if name == "residual-count":
        # This interface emits a Python dictionary, unlike the JSON counters.
        tree = ast.parse(line, mode="eval")
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                keys = [ast.literal_eval(k) for k in node.keys]
                require(len(keys) == len(set(keys)))
        report = ast.literal_eval(tree)
    else:
        report = json.loads(line, object_pairs_hook=unique)
    # Python equality alone treats False, 0.0 and 0 as the same count.
    require(json.dumps(report, sort_keys=True) == json.dumps(expected, sort_keys=True))
    return expected


def read_regular(path):
    require(path.is_file())
    return path.read_bytes()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def local(root, relative):
    require(not relative.is_absolute() and ".." not in relative.parts)
    return root / relative


def run(command, data=b""):
    result = subprocess.run(command, input=data, capture_output=True, timeout=60,
                            env={**os.environ, "LC_ALL": "C"})
    require(not result.stderr)
    return result


def scan(args):
    stage = "inputs"
    try:
        paths = [p.absolute() for p in args.files]
        files = [read_regular(p) for p in paths]
        for data in files:
            require(b"\0" not in data)
            data.decode("utf-8")
        root = args.root.resolve(strict=True)
        require(root.is_dir())
        groups = {}
        versions = {"gate": digest(read_regular(Path(__file__)))}
        for stage, expected in clean_reports(len(paths)).items():
            extra = stage in ("shapes", "hotvals")
            directory = local(root, args.extra_tools if extra else args.tools)
            script = directory / (stage + ".py")
            versions[stage] = digest(read_regular(script))
            command = [sys.executable, "-I", script]
            if stage != "residual-count":
                command.append("scan" if stage == "redact-secrets" else "count")
            if stage == "hotvals":
                index = local(root, args.index)
                require(index.is_file() and index.stat().st_size > 0)
                command.append(index)
            result = run([*command, *paths])
            require(result.returncode == 0)
            groups[stage] = verify(stage, result.stdout, expected)
            require(digest(read_regular(script)) == versions[stage])

        stage = "aiza"
        matches = sum(len(re.findall(rb"AIza[-_a-zA-Z0-9]{35}", data)) for data in files)
        require(matches == 0)
        groups[stage] = {"aiza": matches, "files": len(paths)}

        stage = "widened"
        # A bare identifier also covers the same identifier with a vendor prefix.
        patterns = (
            "[[:xdigit:]]{8}(-[[:xdigit:]]{4}){3}-[[:xdigit:]]{12}",
            "sk_live_[[:alnum:]_]{8,}",
            "xox[a-z]-[-[:alnum:]]{8,}",
            "glpat-[-_[:alnum:]]+",
        )
        result = run(["grep", "-Ec", "|".join(patterns)], b"".join(files))
        require(result.returncode == 1 and result.stdout == b"0\n")
        groups[stage] = {"matches": 0, "exit": result.returncode, "files": len(paths)}

        stage = "inputs"
        require(len(groups) == 9)
        require(all(read_regular(p) == data for p, data in zip(paths, files)))
        return {
            "admitted": True,
            "utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "audience": args.audience,
            "files": [{"sha256": digest(data)} for data in files],
            "versions": versions,
            "groups": groups,
        }
    except (OSError, ValueError, TypeError, SyntaxError, RecursionError, subprocess.SubprocessError):
        # Do not forward input paths, scanner output, exceptions or partial receipts.
        return {"admitted": False, "blocked": stage}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--tools", type=Path, default=Path("."))
    parser.add_argument("--extra-tools", type=Path, default=Path("."))
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--audience", required=True)
    parser.add_argument("files", nargs="+", type=Path)
    receipt = scan(parser.parse_args())
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["admitted"] else 2


if __name__ == "__main__":
    sys.exit(main())
