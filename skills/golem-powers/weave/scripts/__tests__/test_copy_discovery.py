"""Independent range replay through the inventory and discovery CLIs."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import test_domain as domain


class CopyDiscovery(unittest.TestCase):
    def setUp(self):
        self.case = case = domain.Domain()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.x.mkdir(parents=True)
        case.c.mkdir(parents=True)
        self.output = case.work / "corpus-manifest.json"
        self.head = dict(type="user", sessionId="tree", timestamp=domain.START,
                         cwd="/plugin", message=dict(content="Verify synthetic root café " * 10))
        self.left = dict(type="user", timestamp=domain.START,
                         message=dict(content="Verify synthetic left branch"))
        self.right = dict(self.left, message=dict(content="Verify synthetic pink branch"))
        self.extra = dict(self.left, timestamp=domain.END, message=dict(content="Verify synthetic extension"))
        case.write(case.export, dict(schema_version=1, as_of=domain.END, sessions=[]))

    def family(self):
        case = self.case
        case.write(case.c / "a.jsonl", self.head, self.left)
        case.write(case.c / "b.jsonl", self.head, self.right)
        a = (case.c / "a.jsonl").read_bytes()
        self.assertEqual(len(a), (case.c / "b.jsonl").stat().st_size)
        (case.c / "mirror.jsonl.gz").write_bytes(gzip.compress(a))
        data = b"\r\n".join(json.dumps(row, ensure_ascii=False, sort_keys=True).encode()
                              for row in [self.head, self.left, self.extra])
        self.assertLess(len(gzip.compress(data)), len(a))
        (case.c / "long.jsonl.gz").write_bytes(gzip.compress(data))
        case.write(case.c / "empty.jsonl")
        case.write(case.c / "fork.jsonl", dict(self.head, sessionId="fork", forkedFromId="tree"))

    def replay(self, session, expected):
        # No adapter or planner calls: use only the committed manifest contract.
        streams = {}
        for copy in session["copies"]:
            path = Path(copy["src"])
            data = path.read_bytes()
            if path.suffix == ".gz":
                data = gzip.decompress(data)
            sid = copy["source_id"]
            self.assertEqual(session["decoded"][sid]["sha256"], hashlib.sha256(data).hexdigest())
            streams[sid] = data.splitlines(keepends=True)
        covered = {sid: [] for sid in streams}
        actual = []
        for span in session["ranges"]:
            start, end = span["start"], span["end"]
            self.assertLess(start, end)
            self.assertEqual(span["lineage"], session["label"])
            self.assertIn(span["primary"], span["sources"])
            rows = list(map(json.loads, streams[span["primary"]][start:end]))
            actual.extend(rows)
            for sid in span["sources"]:
                lines = streams[sid]
                self.assertEqual(rows, list(map(json.loads, lines[start:end])))
                self.assertEqual(span["bytes"][sid], [len(b"".join(lines[:i])) for i in (start, end)])
                covered[sid].extend(range(start, end))
        for sid, lines in streams.items():
            self.assertEqual(covered[sid], list(range(len(lines))))
        self.assertEqual(actual, expected)

    def test_inventory_replay_and_consumers(self):
        case = self.case
        self.family()
        original = {p: p.read_bytes() for p in case.c.iterdir()}
        # Neither enumeration order nor the largest file covers this sequence.
        expected = [self.head, self.left, self.extra, self.right]
        for reverse in (False, True):
            receipt = case.select()
            self.assertEqual([receipt[k] for k in ("physical", "admitted", "duplicates", "excluded")],
                             [6, 2, 3, 1])
            if reverse:
                units = case.rows()[::-1]
                for unit in units:
                    unit["copies"].reverse()
                case.write(case.manifest, *units)
                receipt.update(sha256=hashlib.sha256(case.manifest.read_bytes()).hexdigest())
                case.write(case.out / "coverage.json", receipt)
            case.discover()
            manifest = json.loads(self.output.read_bytes())
            self.assertEqual(manifest["coverage"], receipt)
            self.assertEqual(manifest["edges"], case.rows("edges.jsonl"))
            excluded, = manifest["excluded_copies"]
            self.assertEqual(excluded["source_id"], case.rows("exclusions.jsonl")[0]["copies"][0]["source_id"])
            self.assertTrue(excluded["empty"])
            fork, session = sorted(manifest["sessions"], key=lambda s: len(s["copies"]))
            self.assertEqual((session["mac"], session["kind"]), ("toy", "unknown"))
            self.replay(fork, [dict(self.head, sessionId="fork", forkedFromId="tree")])
            self.replay(session, expected)
            self.assertEqual([(r["start"], r["end"], len(r["sources"])) for r in session["ranges"]],
                             [(0, 1, 4), (1, 2, 3), (2, 3, 1), (1, 2, 1)])
            if not reverse:
                first = session["ranges"]
            self.assertEqual(session["ranges"], first)
            snapshot = self.output.read_bytes()
            case.cli("weave-run.py", "prepare", "--workdir", case.work)
            self.assertEqual(self.output.read_bytes(), snapshot)
            case.cli("weave-run.py", "batches", "--workdir", case.work)
            batch = json.loads((case.work / "batch-manifest.json").read_bytes())["batches"][0]
            entry, = [s for s in batch["sessions"] if s["label"] == session["label"]]
            self.assertEqual(entry["range_manifest"], str(self.output))
            self.assertNotIn("src", entry)
            ctx = (case.work / "mine-context" / (session["label"] + ".md")).read_text()
            self.assertEqual(ctx.count("[jsonl_line="), 4)
            for number, row in enumerate(expected, 1):
                answer = case.cli("weave-run.py", "show-line", "--workdir", case.work,
                                  "--label", session["label"], "--line", str(number))
                self.assertEqual(json.loads(answer.stdout), row)
        self.assertEqual(original, {p: p.read_bytes() for p in case.c.iterdir()})

    def test_tracked_extension_and_interrupted_rediscovery(self):
        case = self.case
        self.family()
        case.write(case.export, dict(schema_version=1, as_of=domain.END, sessions=[
            dict(provider="claude", session_id="tree", tracked=[dict(path="/plugin", start=domain.END)])]))
        case.select()
        case.discover()
        previous = self.output.read_bytes()
        # Interrupt at the publication boundary after the plan has been built.
        code = """import runpy, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(sys.argv[1]).parent))
sys.argv = sys.argv[1:]
with patch.object(Path, "replace", side_effect=SystemExit(75)):
    runpy.run_path(sys.argv[0], run_name="__main__")
"""
        interrupted = subprocess.run(
            [sys.executable, "-c", code, domain.SCRIPTS / "weave-run.py", "discover",
             "--workdir", case.work, "--hours", "0", "--domain-manifest", case.manifest,
             "--t3-metadata", case.export, "--domain-config", case.config],
            cwd=case.home, env={"HOME": str(case.home)}, timeout=15, capture_output=True)
        self.assertEqual(interrupted.returncode, 75)
        self.assertEqual(self.output.read_bytes(), previous)
        # An interrupted census must also invalidate the old coverage receipt.
        stop = """import sys
sys.path.insert(0, sys.argv.pop(1))
import condense
scan = condense.domain_scan
def interrupt(*args):
    result = scan(*args)
    interrupt.count += 1
    if interrupt.count == 4:
        raise SystemExit(75)
    return result
interrupt.count = 0
condense.domain_scan = interrupt
sys.exit(condense.main())
"""
        interrupted = subprocess.run(
            [sys.executable, "-c", stop, domain.SCRIPTS, "inventory-census", "--mac", "toy",
             "--output-dir", case.out, "--claude-root", case.c, "--codex-root", case.x,
             "--domain", "demo", "--domain-config", case.config, "--as-of", domain.END,
             "--t3-metadata", case.export],
            cwd=case.home, env={"HOME": str(case.home)}, timeout=15, capture_output=True)
        self.assertEqual(interrupted.returncode, 75)
        case.discover(code=2)
        self.assertEqual(self.output.read_bytes(), previous)
        case.select()
        case.discover()
        self.assertEqual(self.output.read_bytes(), previous)

    def test_future_tail_is_verified_but_never_replayed(self):
        case = self.case
        case.write(case.c / "short.jsonl", self.head)
        case.write(case.c / "long.jsonl", self.head, self.extra, dict(self.right, timestamp=domain.LATE))
        case.select()
        case.discover()
        session, = json.loads(self.output.read_bytes())["sessions"]
        primary = session["decoded"][session["source_id"]]
        self.assertLess(primary["end"], primary["size"])
        self.assertEqual(primary["end"], session["size"])
        self.assertEqual(primary["events"], 2)
        case.cli("weave-run.py", "show-line", "--workdir", case.work,
                 "--label", session["label"], "--find", "pink", code=1)
        case.write(case.c / "long.jsonl", self.head, dict(self.right, timestamp=domain.LATE), self.extra)
        case.select()
        case.discover(code=2)

    def test_secondary_branch_same_stat_swap_invalidates_even_first_citation(self):
        case = self.case
        self.family()
        case.select()
        case.discover()
        session = max(json.loads(self.output.read_bytes())["sessions"], key=lambda s: len(s["copies"]))
        path = case.c / "b.jsonl"
        stat = path.stat()
        path.write_bytes(path.read_bytes().replace(b"pink", b"gold"))
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        result = case.cli("weave-run.py", "show-line", "--workdir", case.work,
                          "--label", session["label"], "--line", "1", code=2)
        self.assertEqual(result.stdout, "")
        self.assertIn("decoded source digest mismatch", result.stderr)

    def test_conflicting_identity_or_start_and_duplicate_json_refused(self):
        case = self.case
        case.write(case.c / "base.jsonl", self.head)
        for rows in ([self.head, dict(self.extra, sessionId="other")],
                     [dict(self.head, timestamp=domain.END)], [self.head, self.left]):
            with self.subTest(rows=len(rows)):
                path = case.c / "second.jsonl"
                case.write(path, *rows)
                if rows[-1] == self.left:
                    with path.open("ab") as f:
                        f.write(b'{"k":1,"k":2}\n')
                self.assertTrue(case.select()["complete"])
                case.discover(code=2)
                self.assertFalse(self.output.exists())

    def test_exact_numbers_types_and_no_rejoining(self):
        case = self.case
        for name, number in enumerate(("true", "1", "1.00000000000000001", "1.00000000000000002")):
            path = case.c / f"{name}.jsonl"
            case.write(path, self.head)
            with path.open("a") as f:
                f.write('{"v":' + number + '}\n{}\n')
        case.select()
        case.discover()
        session, = json.loads(self.output.read_bytes())["sessions"]
        self.assertEqual([(r["start"], r["end"]) for r in session["ranges"]], [(0, 1)] + [(1, 3)] * 4)
