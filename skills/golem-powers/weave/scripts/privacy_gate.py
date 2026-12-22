#!/usr/bin/env python3
"""Check masked text with a trusted local scanner installation. Exit 0 admits.

Example: python3 privacy_gate.py --root /local/scanners --tools core
    --extra-tools extra --index local/index.json --audience reader draft.txt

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
from pathlib import Path
import re
import subprocess
import sys


AUDIENCES = ("lead", "reader", "judge", "council", "owner-page", "export", "local-test")
GREP = Path("/usr/bin/grep")
TIMEOUT = 60
# The smallest T3 token is about 286 characters; 120 leaves schema headroom
# while the upload route and dotted shape keep ordinary attachment paths safe.
# Borders and newlines separate whitespace runs, giving each byte one way
# to match even when up to eight consecutive wraps occur at a join.
BORDER = rb'(?:\||\xe2\x94\x82|\\{1,7}u2502)'
EDGE = rb'[ \t]{0,200}(?:' + BORDER + rb'[ \t]{0,200}){0,2}'
NEWLINE = rb'(?:\r?\n|(?:\\{1,7}r)?\\{1,7}n)'
MARK = rb'(?:<redacted:[A-Za-z0-9_-]+>)?'
FOLD = MARK + rb'(?:' + EDGE + rb'(?:' + NEWLINE + EDGE + rb'){1,8})?' + MARK

SEP = rb'(?:\\{0,7}/|\\{1,7}u002f|%2f)'


def route_word(word):
    return FOLD.join(bytes([char]) for char in word)


ROUTE = FOLD.join([SEP, route_word(b'api'), SEP, route_word(b'attachments'),
                   SEP, route_word(b'upload'), SEP])
CHAR = rb'(?:' + FOLD + rb'[A-Za-z0-9_-])'
ATTACHMENT = re.compile(ROUTE + FOLD + rb'(?P<token>[A-Za-z0-9_-]' + CHAR
                        + rb'{39,4000}' + FOLD + rb'\.' + CHAR
                        + rb'{20,43}[A-Za-z0-9_-]*)', re.I)


def attachment_spans(data):
    """Yield the entire folded token, including short wrapped signature tails."""
    for match in ATTACHMENT.finditer(data):
        if len(re.sub(FOLD, b"", match["token"])) >= 120:
            yield match.span("token")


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
        # The scanner prints a Python dictionary. Round-trip its representation
        # so comments and duplicate keys cannot disappear during parsing.
        report = ast.literal_eval(line)
        require(repr(report) == line)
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


def read_index(path):
    """Validate both collections consumed by the local comparison scanner."""
    data = read_regular(path)
    index = json.loads(data, object_pairs_hook=unique)
    require(isinstance(index, dict))
    entries, scoped = index.get("global"), index.get("scoped")
    require(isinstance(entries, list) and isinstance(scoped, dict))
    require(entries or scoped)
    for collection in (entries, scoped):
        require(all(re.fullmatch("[0-9a-f]{64}", entry) for entry in collection))
    return data


def local(root, relative):
    require(not relative.is_absolute() and ".." not in relative.parts)
    return root / relative


def run(command, data=b""):
    # Caller options such as GREP_OPTIONS can change what counts as a match.
    result = subprocess.run(command, input=data, capture_output=True, timeout=TIMEOUT,
                            env={"LC_ALL": "C"})
    require(not result.stderr)
    return result


def scan(args):
    stage = "audience"
    try:
        require(args.audience in AUDIENCES)
        stage = "inputs"
        paths = [p.absolute() for p in args.files]
        files = [read_regular(p) for p in paths]
        for data in files:
            require(b"\0" not in data)
            require(re.search(r"[^\s\ufeff\u200b\u200c\u200d\u2060]", data.decode("utf-8")))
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
                index_data = read_index(index)
                versions["index"] = digest(index_data)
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
        require(not any(any(attachment_spans(data)) for data in files))
        # A bare identifier also covers the same identifier with a vendor prefix.
        patterns = (
            "[[:xdigit:]]{8}(-[[:xdigit:]]{4}){3}-[[:xdigit:]]{12}",
            "sk_live_[[:alnum:]_]{8,}",
            "xox[a-z]-[-[:alnum:]]{8,}",
            "glpat-[-_[:alnum:]]+",
        )
        versions["grep"] = digest(read_regular(GREP))
        result = run([GREP, "-Ec", "|".join(patterns)], b"\n".join(files))
        require(result.returncode == 1 and result.stdout == b"0\n")
        require(digest(read_regular(GREP)) == versions["grep"])
        groups[stage] = {"matches": 0, "exit": result.returncode, "files": len(paths),
                         "path": str(GREP)}

        stage = "hotvals"
        require(read_regular(index) == index_data)
        stage = "inputs"
        require(len(groups) == 9)
        require(all(read_regular(p) == data for p, data in zip(paths, files)))
        return {
            "admitted": True,
            "utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "audience": args.audience,
            "index": {"path": str(args.index), "bytes": len(index_data)},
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
    parser.add_argument("--audience", required=True, help=", ".join(AUDIENCES))
    parser.add_argument("files", nargs="+", type=Path)
    receipt = scan(parser.parse_args())
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["admitted"] else 2


if __name__ == "__main__":
    sys.exit(main())
