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
        case.write(case.export, dict(schema_version=1, as_of=domain.CUTOFF, sessions=[]))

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
            parts = data.split(b"\n")
            streams[sid] = [part + b"\n" for part in parts[:-1]]
            if parts[-1]:
                streams[sid].append(parts[-1])
            self.assertEqual(len(streams[sid]), session["decoded"][sid]["events"])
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

    def test_rebalanced_exclusion_cannot_hide_extension(self):
        case = self.case
        self.family()
        case.write(case.c / "anonymous.jsonl", self.left)
        receipt = case.select()
        case.discover()
        negatives = json.loads(self.output.read_bytes())["excluded_copies"]
        self.assertCountEqual([e["empty"] for e in negatives], [True, False])
        self.assertTrue(all(e["source_id"] == e["unit_id"] for e in negatives))
        previous = self.output.read_bytes()

        units = case.rows()
        family = max(units, key=lambda u: len(u["copies"]))
        long, = [c for c in family["copies"] if c["src"].endswith("long.jsonl.gz")]
        family["copies"].remove(long)
        family["ended_at"] = family["started_at"]
        case.write(case.manifest, *units)
        receipt["excluded"] += 1
        receipt["duplicates"] -= 1
        receipt["sha256"] = hashlib.sha256(case.manifest.read_bytes()).hexdigest()
        case.write(case.out / "coverage.json", receipt)
        exclusions = case.rows("exclusions.jsonl")
        wrong_provider = hashlib.sha256(json.dumps(["codex", "tree", None]).encode()).hexdigest()
        for variant, key in (("self_key", long["source_id"]), ("fake_key", hashlib.sha256(b"fake").hexdigest()),
                             ("wrong_provider", wrong_provider)):
            with self.subTest(variant=variant):
                moved = dict(unit_id=key, reason="no_match", uncertainty=[],
                             copies=[dict(long, reasons=[], operations=[])])
                case.write(case.out / "exclusions.jsonl", *exclusions, moved)
                result = case.discover(code=2)
                self.assertEqual(result.stderr, "weave-run: invalid or incomplete domain inventory\n")
                self.assertEqual(self.output.read_bytes(), previous)

    def test_no_shared_first_event_keeps_and_flags_both_branches(self):
        case = self.case
        other = dict(self.head, message=dict(content="Verify synthetic other root"))
        case.write(case.c / "a.jsonl", self.head, self.left)
        case.write(case.c / "b.jsonl", other, self.left)
        case.select()
        case.discover()
        session, = json.loads(self.output.read_bytes())["sessions"]
        self.replay(session, [self.head, self.left, other, self.left])
        self.assertEqual(session["uncertainty"], [session["label"] + ": no shared first event"])

    def test_raw_cr_is_json_whitespace(self):
        case = self.case
        head = json.dumps(self.head).encode().replace(b", ", b",\r", 1) + b"\n"
        (case.c / "a.jsonl").write_bytes(head)
        data = head + json.dumps(self.extra).encode() + b"\n"
        (case.c / "b.jsonl.gz").write_bytes(gzip.compress(data))
        case.select()
        case.discover()
        session, = json.loads(self.output.read_bytes())["sessions"]
        self.replay(session, [self.head, self.extra])
        result = case.cli("weave-run.py", "show-line", "--workdir", case.work,
                          "--label", session["label"], "--line", "2")
        self.assertEqual(json.loads(result.stdout), self.extra)

    def partition_family(self):
        case = self.case
        receipt = case.select()
        units = case.rows()
        names = [Path(u["copies"][0]["src"]).name.split(".")[0] for u in units]
        case.partition_ledger(names, root_members=names)
        return receipt, units

    def test_partition_digest_covers_both_branches(self):
        def digest(rows):
            ordered = sorted(rows, key=lambda row: (row["start"], row["primary"]))
            data = json.dumps(ordered, sort_keys=True, separators=(",", ":")).encode()
            return hashlib.sha256(data).hexdigest()

        case = self.case
        self.family()
        receipt, units = self.partition_family()
        previous = None
        for reverse in (False, True):
            if reverse:
                for unit in units:
                    unit["copies"].reverse()
                case.write(case.manifest, *reversed(units))
                receipt.update(sha256=hashlib.sha256(case.manifest.read_bytes()).hexdigest())
                case.write(case.out / "coverage.json", receipt)
            case.partition_discover("--t3-metadata", case.export)
            sessions = json.loads(self.output.read_bytes())["sessions"]
            fork, tree = sorted(sessions, key=lambda s: len(s["copies"]))
            self.replay(tree, [self.head, self.left, self.extra, self.right])
            self.assertNotIn("decoded_sha256", tree)
            self.assertEqual(len([r for r in tree["ranges"] if r["start"] == 1]), 2)
            for session in (tree, fork):
                expected = []
                paths = {c["source_id"]: Path(c["src"]) for c in session["copies"]}
                for span in session["ranges"]:
                    sid = span["primary"]
                    path = paths[sid]
                    data = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
                    expected.append(dict(primary=sid, start=span["start"], end=span["end"],
                                         decoded_sha256=hashlib.sha256(data).hexdigest()))
                self.assertEqual(session["partition_digest"], digest(expected))
                if session is tree:
                    # Source IDs include a random temporary root. Freeze only that
                    # input for the golden vector, retaining the actual range data.
                    stable = [dict(row, primary=paths[row["primary"]].name) for row in expected]
                    self.assertEqual(digest(stable),
                                     "b16d682792473882211e346ce0474ece34e105923039bc208641e672b8bdb016")
                for i in range(len(expected)):
                    self.assertNotEqual(session["partition_digest"], digest(expected[:i] + expected[i + 1:]))
            if previous is not None:
                self.assertEqual(sessions, previous)
            previous = sessions

    def test_partition_bounds_secondary_branch_independently(self):
        case = self.case
        self.family()
        call = dict(type="assistant", timestamp=domain.END, sessionId="tree",
                    message=dict(content=[dict(type="tool_use", name="Workflow", id="link", input={})]))
        case.write(case.c / "b.jsonl", self.head, call)
        self.partition_family()
        case.partition_discover("--t3-metadata", case.export, code=2)
        self.assertFalse(self.output.exists())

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
            # The continuing gzip stream wins over both physically larger files.
            ids = {Path(c["src"]).name: c["source_id"] for u in case.rows() for c in u["copies"]}
            continuing = ids["long.jsonl.gz"]
            self.assertEqual([r["primary"] for r in session["ranges"]],
                             [continuing, continuing, continuing, ids["b.jsonl"]])
            self.assertEqual(session["source_id"], continuing)
            self.assertEqual(session["src"], str(case.c / "long.jsonl.gz"))
            branch = original[case.c / "b.jsonl"].partition(b"\n")[2]
            self.assertEqual(session["size"], len(gzip.decompress(original[case.c / "long.jsonl.gz"])) + len(branch))
            self.assertNotIn("decoded_sha256", session)
            self.assertEqual([r["primary"] for r in fork["ranges"]], [ids["fork.jsonl"]])
            self.assertEqual(fork["src"], str(case.c / "fork.jsonl"))
            fork_data = original[case.c / "fork.jsonl"]
            self.assertEqual(fork["size"], len(fork_data))
            self.assertEqual(fork["decoded_sha256"], hashlib.sha256(fork_data).hexdigest())
            self.assertEqual(session["uncertainty"], [])
            if not reverse:
                first = manifest["sessions"]
            self.assertEqual(manifest["sessions"], first)
            self.assertEqual([c["source_id"] for c in session["copies"]], sorted(session["decoded"]))
            self.assertEqual(list(session["decoded"]), sorted(session["decoded"]))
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
        case.write(case.export, dict(schema_version=1, as_of=domain.CUTOFF, sessions=[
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
             "--domain", "demo", "--domain-config", case.config, "--as-of", domain.CUTOFF,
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
        # The partition prefix rule still applies to an admitted stream.
        case.write(case.c / "long.jsonl", self.head, dict(self.right, timestamp=domain.LATE), self.left)
        self.partition_family()
        case.partition_discover("--t3-metadata", case.export, code=2)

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
