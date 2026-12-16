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

    def check(self, reason=None, *, reports=None):
        if reports is None:
            reports = self.reports
        self.plan.write_bytes(json.dumps(self.assign).encode())
        self.receipts.write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in reports))
        result = subprocess.run([sys.executable, SCRIPTS / "view_check.py", self.source,
                                 self.view, self.plan, self.receipts], capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0 if reason is None else 1)
        self.assertEqual(result.stderr, b"")
        if reason is None:
            return json.loads(result.stdout)
        self.assert_rejection(result.stdout, reason)

    def assert_rejection(self, output, reason):
        # All negative cases pin the code and the entire wire response, including
        # the absence of duplicate keys, source text and extra diagnostics.
        expected = {"disposition": "reject", "reason": reason}
        self.assertEqual(output, (json.dumps(expected) + "\n").encode())

    def test_reject_only_emits_fixed_code_and_disposition(self):
        self.source.write_bytes(b'{"marker":')
        self.check("malformed_input")
        self.source.write_bytes(b'{"marker":1,"marker":2}')
        self.check("duplicate_key")
        self.source = self.source.with_name("marker")
        self.check("missing_or_indirect_file")
        result = subprocess.run([sys.executable, SCRIPTS / "view_check.py", "marker"],
                                capture_output=True, timeout=10)
        self.assertEqual((result.returncode, result.stderr), (1, b""))
        self.assert_rejection(result.stdout, "usage")

    def test_complete_with_two_turn_overlap_and_multipart_utf8(self):
        self.reports.reverse()
        self.assertEqual(self.check(), dict(disposition="accept", primary=8,
                         overlap=5, segments=2, overflow=3, findings=1))

    def test_complete_single_reader_without_findings(self):
        self.assign["segments"].pop()
        self.assign["segments"][0]["last"] = 17
        self.reports[0]["events"].append(self.reports.pop(1)["events"][-1])
        self.reports[0]["findings"].clear()
        self.assertEqual(self.check()["overlap"], 0)

    def test_invented_or_invalid_span(self):
        for changes in (dict(line_end=18), dict(line_start=11, event_ids=[f"e{i}" for i in range(11, 17)]),
                        dict(line_start=16, line_end=15, event_ids=[]), dict(quote="marker"),
                        dict(event_ids=["e12", "e13", "e14", "e15", "e10"]),
                        dict(line_start=12.0), dict(source_path="elsewhere"), dict(revision="v1"),
                        dict(stream="other"), dict(session="other"), dict(source_sha256="old")):
            with self.subTest(fields=list(changes)):
                reports = copy.deepcopy(self.reports)
                reports[0]["findings"][0].update(changes)
                reason = "stale_digest" if "source_sha256" in changes else "finding"
                self.check(reason, reports=reports)
        self.reports[1]["findings"] = [dict(line_start=10, line_end=10, quote="[WITHHELD]",
                                           event_ids=["e10"])]
        self.check("finding")

    def test_provenance(self):
        for field in ("stream", "revision", "source_sha256"):
            with self.subTest(field=field):
                reports = copy.deepcopy(self.reports)
                reports[1][field] = "marker"
                reason = "stale_digest" if field == "source_sha256" else "provenance"
                self.check(reason, reports=reports)
        self.source.write_bytes(self.source.read_bytes() + b"\n")
        self.check("stale_digest")

    def test_missing_extra_duplicate_or_bad_receipts(self):
        for reason, mutation in (
            ("missing_reader", lambda r: r.pop()),
            ("missing_reader", lambda r: r.pop(0)),
            ("duplicate_reader", lambda r: r.append(r[0])),
            ("gap", lambda r: r[0]["events"].pop(2)),
            ("gap", lambda r: r[1]["events"].pop()),
            ("event_mismatch", lambda r: r[0]["events"][6].update(id="e10")),
            ("event_mismatch", lambda r: r[0]["events"][4].update(size_bytes=8001)),
            ("overlap", lambda r: r[1]["events"][0].update(primary=True)),
            ("gap", lambda r: r[1]["events"].pop(0)),
            ("out_of_order", lambda r: r[1]["events"].append(r[0]["events"][0])),
            ("event_mismatch", lambda r: r[1]["events"][-1].update(primary=1)),
            ("overflow", lambda r: r[2]["part"].update(start=4001)),
            ("overflow", lambda r: r[3]["part"].update(end=8001)),
            ("overflow", lambda r: r[2]["part"].update(sha256="marker")),
            ("overflow", lambda r: r[2].update(part=r[3]["part"])),
            ("receipt", lambda r: r[2].update(events=r[0]["events"])),
            ("receipt", lambda r: r[0].update(compacted=True)),
            ("unassigned", lambda r: r.append(dict(r[0], reader="unassigned"))),
        ):
            with self.subTest(line=mutation.__code__.co_firstlineno):
                reports = copy.deepcopy(self.reports)
                mutation(reports)
                self.check(reason, reports=reports)

    def test_duplicate_row_within_receipt(self):
        events = self.reports[0]["events"]
        events.insert(3, events[2])
        self.check("duplicate_row")

    def test_swapped_rows_within_receipt(self):
        events = self.reports[0]["events"]
        events[2], events[3] = events[3], events[2]
        self.check("out_of_order")

    def test_duplicate_overflow_slot_for_distinct_readers(self):
        self.assign["overflow"].append(dict(self.assign["overflow"][0], reader="other"))
        self.reports.append(dict(self.reports[2], reader="other"))
        self.check("duplicate_slot")

    def test_unassigned_final_event_with_intact_view(self):
        self.assign["segments"].pop()
        self.reports.pop(1)
        self.check("gap")

    def test_duplicate_primary_in_both_plan_and_receipt(self):
        self.assign["segments"][1]["first"] = 16
        # The two turns before 16 begin at 10. Only primary ownership is wrong.
        refs = self.reports[0]["events"] + self.reports[1]["events"][-1:]
        self.reports[1]["events"] = [dict(e, primary=e["row"] >= 16) for e in refs]
        self.check("overlap")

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
        self.check("context")
        self.assign["segments"].pop()
        self.assign["segments"][0]["last"] = 17
        self.reports[0]["events"].append(self.reports.pop(1)["events"][-1])
        self.assertEqual(self.check()["primary"], 8)

    def test_self_consistent_omissions_and_split_turn(self):
        self.assign["overflow"].pop()
        omitted = self.reports.pop()
        self.check("uncovered_overflow")
        self.assign["overflow"].append(dict(reader=omitted["reader"], slot=omitted["part"]["slot"]))
        self.reports.append(omitted)
        self.assign["segments"][0]["last"] = 15
        self.reports[0]["events"].pop()
        self.reports[0]["findings"].clear()
        self.check("gap")
        self.assign["segments"][1]["first"] = 16
        self.reports[1]["events"][-2]["primary"] = True
        self.reports[1]["events"][:0] = [dict(e, primary=False) for e in self.reports[0]["events"][:2]]
        self.check()
        self.assign["segments"][0]["last"] = 14
        self.assign["segments"][1]["first"] = 15
        self.reports[0]["events"].pop()
        self.reports[1]["events"][-3]["primary"] = True
        self.check("context")

    def test_changed_view(self):
        manifest = self.view / "view.json"
        view = json.loads(manifest.read_bytes())
        view["rows"][4][3]["call_id"] = "one"
        manifest.write_bytes(json.dumps(view).encode())
        self.check("event_mismatch")

    def test_edited_overflow_reuses_codec_reason(self):
        (self.view / "3-4000.txt").write_bytes(b"z")
        self.check("bad_range_or_payload_digest")

    def test_missing_final_event_even_with_adjusted_bounds(self):
        manifest = self.view / "view.json"
        view = json.loads(manifest.read_bytes())
        view["rows"].pop()
        view.update(last=16, last_complete="e16")
        manifest.write_bytes(json.dumps(view).encode())
        # Keep the independent plan and receipts intact to isolate codec verification.
        self.check("revision_or_bounds_mismatch")
