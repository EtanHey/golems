"""Discovery must use the same exclusive instant as the domain census."""
import hashlib
import importlib.util
import json
import sys
import unittest

import test_domain as domain
from test_domain import CUTOFF, END, SCRIPTS


class DomainCutoff(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SCRIPTS))
        cls.addClassCleanup(sys.path.remove, str(SCRIPTS))
        import condense
        import domain_partition

        spec = importlib.util.spec_from_file_location("weave_run", SCRIPTS / "weave-run.py")
        cls.runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.runner)
        cls.partition = domain_partition
        cls.key = condense.native_key("claude", "tree")
        cls.cutoff = condense.utc(CUTOFF)
        cls.last = condense.utc(END)

    def setUp(self):
        self.case = domain.Domain()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.x.mkdir(parents=True)
        self.case.write(self.case.export, dict(schema_version=1, as_of=CUTOFF, sessions=[]))
        self.before = dict(type="user", timestamp=END, sessionId="tree", cwd="/plugin")
        self.boundary = dict(self.before, timestamp=CUTOFF)

    def copy(self, *rows):
        path = self.case.c / "tree.jsonl"
        self.case.write(path, *rows)
        info = path.stat()
        return dict(src=str(path), size=info.st_size, mtime=info.st_mtime)

    def test_tracking_must_start_before_cutoff(self):
        case = self.case
        self.copy(self.before, self.boundary)
        folders = [dict(path="/plugin", start=at) for at in (END, CUTOFF)]
        case.write(case.export, dict(schema_version=1, as_of=CUTOFF, sessions=[
            dict(provider="claude", session_id="tree", tracked=folders)]))
        tracking, _ = self.runner._tracking_evidence(case.export, case.config, case.select(), self.cutoff)
        self.assertEqual(tracking[self.key], ("claude", [(self.last, None)]))

    def test_source_exclusion_cannot_hide_an_earlier_identity(self):
        check = self.runner._source_exclusion_empty
        with self.assertRaisesRegex(ValueError, "unexpected native session identity"):
            check(self.copy(self.before), self.cutoff, None, [self.case.c])
        self.assertFalse(check(self.copy(self.boundary), self.cutoff, None, [self.case.c]))

    def test_discovery_verifies_tail_but_replays_only_prefix(self):
        case = self.case
        copy = self.copy(self.before, self.boundary)
        case.select()
        case.discover()
        session, = json.loads((case.work / "corpus-manifest.json").read_bytes())["sessions"]
        decoded = session["decoded"][session["source_id"]]
        self.assertEqual(decoded["size"], copy["size"])
        self.assertEqual(decoded["events"], 1)
        self.assertLess(decoded["end"], decoded["size"])

    def test_exclusion_discards_leading_boundary_identity(self):
        copy = self.copy(dict(self.boundary, sessionId="outside"), self.before)
        window = self.runner._copy_window(copy, self.cutoff, "claude", self.key, require_window=False)
        self.assertEqual(window[:2], (self.last, self.last))

    def test_boundary_does_not_end_a_future_only_prefix(self):
        copy = self.copy(dict(self.before, timestamp=domain.LATE), dict(self.boundary, sessionId="outside"),
                         self.before)
        window = self.runner._copy_window(copy, self.cutoff, "claude", self.key, require_window=False)
        self.assertEqual(window[:2], (self.last, self.last))

    def test_boundary_cannot_change_native_identity_or_window(self):
        copy = self.copy(self.before, dict(self.boundary, sessionId="outside"))
        window = self.runner._copy_window(copy, self.cutoff, "claude", self.key)
        self.assertEqual(window[:2], (self.last, self.last))

    def test_rehashed_inclusive_inventory_is_rejected(self):
        case = self.case
        self.copy(self.before, self.boundary)
        receipt = case.select()
        unit, = case.rows()
        self.assertEqual(unit["ended_at"], self.last.isoformat())
        case.write(case.manifest, dict(unit, ended_at=self.cutoff.isoformat()))
        receipt["sha256"] = hashlib.sha256(case.manifest.read_bytes()).hexdigest()
        case.write(case.out / "coverage.json", receipt)
        case.discover(code=2)

    def test_partition_only_uses_parents_before_cutoff(self):
        copy = self.copy(dict(self.before, parentSessionId="inside"),
                         dict(self.boundary, parentSessionId="outside"))
        state = self.partition.DiskState(":memory:")
        self.addCleanup(state.db.close)
        _, targets, bad = self.partition._native(self.key, "claude", copy, self.cutoff, state)
        self.assertFalse(bad)
        self.assertEqual(targets, [({"inside"}, False)])
