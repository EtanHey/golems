"""Synthetic reader receipts against an actual view_pack directory."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]


class Coverage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.source, self.view = root / "source", root / "view"
        self.plan, self.receipts = root / "assignments", root / "receipts"
        for path in (self.source, self.plan, self.receipts):
            path.touch(mode=0o600)
        prefix = "x" * 4000
        rows = [
            ("ask", "marker", "a", {}),
            ("echo", "marker", "a", {"echo_of": "e10"}),
            ("call", "probe", "b", {"call_id": "one"}),
            ("call", "probe", "b", {"call_id": "two"}),
            ("result", prefix * 2 + "β", "b", {"call_id": "two", "failed": True}),
            ("result", prefix + "α", "b", {"call_id": "one"}),
            ("ask", "marker", "c", {}),
            ("outcome", "marker", "d", {}),
        ]
        events = [dict(row=i, id=f"e{i}", text=text, turn_id=turn, kind=kind, **extra)
                  for i, (kind, text, turn, extra) in enumerate(rows, 10)]
        self.data = dict(stream="demo", revision="v2", first=10, last=17,
                         last_complete="e17", events=events)
        self.source.write_bytes(json.dumps(self.data).encode())
        subprocess.run([sys.executable, SCRIPTS / "view_pack.py", "pack", self.source, self.view],
                       capture_output=True, check=True, timeout=10)

        # Construct independently of the view. Body 2 has two overflow slots, body 3 one.
        identity = dict(stream="demo", revision="v2",
                        source_sha256=hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assign = dict(**identity, segments=[dict(reader="left", first=10, last=16),
                                                dict(reader="right", first=17, last=17)],
                           overflow=[])
        self.reports = []
        for reader, start, primary in (("left", 10, 10), ("right", 12, 17)):
            refs = [dict(row=i, id=f"e{i}", size_bytes=len(rows[i-10][1].encode()),
                         primary=i >= primary)
                    for i in range(start, 17 if reader == "left" else 18)]
            self.reports.append(dict(**identity, reader=reader, events=refs, findings=[]))
        self.reports[0]["findings"].append(dict(line_start=12, line_end=16, quote="[WITHHELD]",
                                                event_ids=[f"e{i}" for i in range(12, 17)]))
        for n, (slot, start, text) in enumerate([
            ("2-4000", 4000, prefix), ("2-8000", 8000, "β"), ("3-4000", 4000, "α")
        ]):
            reader = f"extra{n}"
            self.assign["overflow"].append(dict(reader=reader, slot=slot))
            part = dict(slot=slot, start=start, end=start + len(text.encode()),
                        sha256=hashlib.sha256(text.encode()).hexdigest())
            self.reports.append(dict(**identity, reader=reader, part=part))

    def check(self, ok=False, reports=None):
        if reports is None:
            reports = self.reports
        self.plan.write_bytes(json.dumps(self.assign).encode())
        self.receipts.write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in reports))
        result = subprocess.run([sys.executable, SCRIPTS / "view_check.py", self.source,
                                 self.view, self.plan, self.receipts], capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0 if ok else 1)
        self.assertEqual(result.stderr, b"")
        if ok:
            return json.loads(result.stdout)
        self.assertEqual(json.loads(result.stdout), {"disposition": "reject"})

    def test_complete_with_two_turn_overlap_and_multipart_utf8(self):
        self.reports.reverse()
        self.assertEqual(self.check(ok=True), dict(disposition="accept", primary=8,
                         overlap=5, segments=2, overflow=3, findings=1))

    def test_complete_single_reader_without_findings(self):
        self.assign["segments"].pop()
        self.assign["segments"][0]["last"] = 17
        self.reports[0]["events"].append(self.reports.pop(1)["events"][-1])
        self.reports[0]["findings"].clear()
        self.assertEqual(self.check(ok=True)["overlap"], 0)

    def test_invented_or_invalid_span(self):
        for changes in (dict(line_end=18), dict(line_start=11, event_ids=[f"e{i}" for i in range(11, 17)]),
                        dict(line_start=16, line_end=15, event_ids=[]), dict(quote="marker"),
                        dict(event_ids=["e12", "e13", "e14", "e15", "e10"]),
                        dict(line_start=12.0), dict(source_path="elsewhere"), dict(revision="v1"),
                        dict(stream="other"), dict(session="other"), dict(source_sha256="old")):
            with self.subTest(fields=list(changes)):
                reports = copy.deepcopy(self.reports)
                reports[0]["findings"][0].update(changes)
                self.check(reports=reports)
        self.reports[1]["findings"] = [dict(line_start=10, line_end=10, quote="[WITHHELD]",
                                           event_ids=["e10"])]
        self.check()

    def test_provenance(self):
        for field in ("stream", "revision", "source_sha256"):
            with self.subTest(field=field):
                reports = copy.deepcopy(self.reports)
                reports[1][field] = "marker"
                self.check(reports=reports)
        self.source.write_bytes(self.source.read_bytes() + b"\n")
        self.check()

    def test_missing_extra_duplicate_or_bad_receipts(self):
        for mutation in (
            lambda r: r.pop(), lambda r: r.pop(0), lambda r: r.append(r[0]),
            lambda r: r[0]["events"].pop(2), lambda r: r[1]["events"].pop(),
            lambda r: r[0]["events"][6].update(id="e10"),
            lambda r: r[0]["events"][4].update(size_bytes=8001),
            lambda r: r[1]["events"][0].update(primary=True),
            lambda r: r[1]["events"].pop(0), lambda r: r[1]["events"].append(r[0]["events"][0]),
            lambda r: r[1]["events"][-1].update(primary=1),
            lambda r: r[2]["part"].update(start=4001), lambda r: r[3]["part"].update(end=8001),
            lambda r: r[2]["part"].update(sha256="marker"), lambda r: r[2].update(part=r[3]["part"]),
            lambda r: r[2].update(events=r[0]["events"]), lambda r: r[0].update(compacted=True),
            lambda r: r.append(dict(r[0], reader="unassigned")),
        ):
            with self.subTest(line=mutation.__code__.co_firstlineno):
                reports = copy.deepcopy(self.reports)
                mutation(reports)
                self.check(reports=reports)

    def test_unassigned_final_event_with_intact_view(self):
        self.assign["segments"].pop()
        self.reports.pop(1)
        self.check()

    def test_duplicate_primary_in_both_plan_and_receipt(self):
        self.assign["segments"][1]["first"] = 16
        self.reports[1]["events"][-2]["primary"] = True
        self.check()

    def test_missing_turn_ids_only_allowed_for_whole_stream(self):
        for event in self.data["events"]:
            del event["turn_id"]
        self.source.write_bytes(json.dumps(self.data).encode())
        digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        for item in [self.assign, *self.reports]:
            item["source_sha256"] = digest
        self.view = self.view.with_name("unsplit")
        subprocess.run([sys.executable, SCRIPTS / "view_pack.py", "pack", self.source, self.view],
                       capture_output=True, check=True, timeout=10)
        self.check()
        self.assign["segments"].pop()
        self.assign["segments"][0]["last"] = 17
        self.reports[0]["events"].append(self.reports.pop(1)["events"][-1])
        self.assertEqual(self.check(ok=True)["primary"], 8)

    def test_invalid_source_and_untrusted_paths_never_printed(self):
        self.source.write_bytes(b'{"marker":1,"marker":2}')
        self.check()
        self.source = self.source.with_name("marker")
        self.check()

    def test_self_consistent_omissions_and_split_turn(self):
        self.assign["overflow"].pop()
        omitted = self.reports.pop()
        self.check()
        self.assign["overflow"].append(dict(reader=omitted["reader"], slot=omitted["part"]["slot"]))
        self.reports.append(omitted)
        self.assign["segments"][0]["last"] = 15
        self.reports[0]["events"].pop()
        self.reports[0]["findings"].clear()
        self.check()
        self.assign["segments"][1]["first"] = 16
        self.reports[1]["events"][-2]["primary"] = True
        self.reports[1]["events"][:0] = [dict(e, primary=False) for e in self.reports[0]["events"][:2]]
        self.check(ok=True)
        self.assign["segments"][0]["last"] = 14
        self.assign["segments"][1]["first"] = 15
        self.reports[0]["events"].pop()
        self.reports[1]["events"][-3]["primary"] = True
        self.check()

    def test_changed_view(self):
        manifest = self.view / "view.json"
        view = json.loads(manifest.read_bytes())
        view["rows"][4][3]["call_id"] = "one"
        manifest.write_bytes(json.dumps(view).encode())
        self.check()

    def test_missing_final_event_even_with_adjusted_bounds(self):
        manifest = self.view / "view.json"
        view = json.loads(manifest.read_bytes())
        view["rows"].pop()
        view.update(last=16, last_complete="e16")
        manifest.write_bytes(json.dumps(view).encode())
        self.assign["segments"].pop()
        self.reports.pop(1)
        self.check()
