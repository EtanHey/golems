"""Synthetic CLI checks. The source is the oracle, independent of the view."""
import hashlib
import importlib.util
import json
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

CLI = Path(__file__).resolve().parents[1] / "view_pack.py"


def sample():
    prefix = "p" * 4000
    events = [
        ("ask", "Run both", {}),
        ("echo", "Run both", {"echo_of": "e10"}),
        ("call", "probe", {"call_id": "a"}),
        ("call", "probe", {"call_id": "b"}),
        ("result", prefix + "β\r\n", {"call_id": "b", "outcome": "failed"}),
        ("refusal", "Denied", {"decision": "stop"}),
        ("result", prefix + "α\r\n", {"call_id": "a", "outcome": "ok"}),
        ("ask", "Run both", {}),
        ("correction", "Keep the failure", {"supersedes": "e17"}),
    ]
    return dict(stream="demo", revision="rev-3", first=10, last=18, last_complete="e18",
                events=[dict(row=i, id=f"e{i}", kind=kind, text=text, **fields)
                        for i, (kind, text, fields) in enumerate(events, 10)])


class ViewPackTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.source = Path(root.name) / "source.json"
        self.view = Path(root.name) / "view"
        self.manifest = self.view / "view.json"
        self.write(sample())

    def write(self, source):
        self.source.write_text(json.dumps(source), encoding="utf-8")

    def cli(self, action, *args, code=0, reason=None, umask=-1):
        result = subprocess.run([sys.executable, str(CLI), action, self.source, self.view, *args],
                                capture_output=True, timeout=10, umask=umask)
        self.assertEqual(result.returncode, code, result.stderr)
        if code:
            self.assertEqual(result.stdout, b"")
            self.assertIn(b"view-pack:", result.stderr)
            self.assertNotIn(b"synthetic-marker", result.stderr)
            if reason:
                self.assertEqual(result.stderr.decode().strip(), f"view-pack: {reason}")
        return result.stdout

    def pack(self, *args):
        self.cli("pack", *args)
        return json.loads(self.manifest.read_bytes())

    def reject(self, view):
        self.manifest.write_text(json.dumps(view), encoding="utf-8")
        self.cli("verify", code=1)

    def test_roundtrip(self):
        view = self.pack()
        self.assertEqual(json.loads(self.cli("verify")), sample())
        self.assertEqual([r[1] for r in view["rows"]], [f"e{i}" for i in range(10, 19)])
        self.assertEqual([r[2] for r in view["rows"] if r[2] in ("ask", "echo", "refusal")],
                         ["ask", "echo", "refusal", "ask"])
        self.assertEqual(len({view["rows"][i][-1] for i in (0, 1, 7)}), 1)
        self.assertEqual(self.manifest.read_bytes().count(b"p" * 4000), 1)
        self.assertEqual(len(list(self.view.glob("*.txt"))), 2)

    def test_missing_tail_even_with_rewritten_bounds(self):
        view = self.pack()
        view["rows"].pop()
        view.update(last=17, last_complete="e17")
        self.reject(view)

    def test_row_count_missing_repeated_tail(self):
        source = sample()
        source["events"][-1]["text"] = source["events"][0]["text"]
        self.write(source)
        view = self.pack()
        removed = view["rows"].pop()
        self.assertEqual(removed[-1], view["rows"][0][-1])
        self.reject(view)

    def test_row_count_duplicate_tail(self):
        view = self.pack()
        view["rows"].append(view["rows"][-1])
        self.reject(view)

    def reject_source(self, index, reason, **changes):
        source = sample()
        event = source["events"][index]
        for key, value in changes.items():
            if value is None:
                del event[key]
            else:
                event[key] = value
        self.write(source)
        self.cli("pack", code=1, reason=reason)
        self.assertFalse(self.view.exists())

    def test_unknown_kind(self):
        self.reject_source(4, "unknown kind", kind="tool_result", call_id=None)
        self.reject_source(4, "unknown kind", kind="Result", call_id="absent")

    def test_stray_call_id(self):
        self.reject_source(5, "unexpected call id", call_id="a")

    def test_stray_echo_of(self):
        self.reject_source(7, "unexpected echo link", echo_of="e10")

    def test_missing_result_call_id(self):
        self.reject_source(4, "missing call id", call_id=None)

    def test_dangling_result(self):
        self.reject_source(4, "unknown call", call_id="absent")

    def test_duplicate_result(self):
        self.reject_source(6, "duplicate result", call_id="b")

    def test_reversed_results_cannot_be_relinked(self):
        view = self.pack()
        a, b = view["rows"][4], view["rows"][6]
        a[3]["call_id"], b[3]["call_id"] = b[3]["call_id"], a[3]["call_id"]
        self.reject(view)

    def test_swapped_payloads_after_common_prefix(self):
        view = self.pack()
        a, b = view["rows"][4], view["rows"][6]
        a[-1], b[-1] = b[-1], a[-1]
        self.reject(view)

    def test_clipped_result(self):
        self.pack()
        part = next(self.view.glob("*.txt"))
        part.write_bytes(part.read_bytes()[:-1])
        self.cli("verify", code=1)

    def test_clipped_result_with_rewritten_receipt(self):
        view = self.pack()
        part = view["bodies"][view["rows"][4][-1]][1][0]
        path = self.view / (part["slot"] + ".txt")
        data = path.read_bytes()[:-2]
        path.write_bytes(data)
        part.update(end=part["start"] + len(data), sha256=hashlib.sha256(data).hexdigest())
        self.reject(view)

    def test_multi_part_utf8(self):
        source = sample()
        source["events"][0]["text"] = source["events"][1]["text"] = "a🚲" * 6
        self.write(source)
        self.pack("--part-bytes", "7")
        self.assertEqual(json.loads(self.cli("verify")), source)

    def test_source_invariants(self):
        for change in (
            lambda s: s["events"].pop(),
            lambda s: s.update(last_complete="e17"),
            lambda s: s.update(revision=""),
            lambda s: s["events"][1].update(row=12),
            lambda s: s["events"][2].update(id="e10"),
            lambda s: s["events"][1].update(echo_of="e17"),
            lambda s: s["events"][6].update(truncated=True),
            lambda s: s["events"][6].update(size_bytes=4005),
            lambda s: s["events"][5].update(kind="compaction"),
            lambda s: s["events"][5].update(compacted=True),
        ):
            source = sample()
            change(source)
            self.write(source)
            self.cli("pack", code=1)
            self.assertFalse(self.view.exists())

    def test_revision_and_refusal(self):
        view = self.pack()
        view["revision"] = "rev-4"
        self.reject(view)
        view["revision"] = "rev-3"
        rows = view["rows"]
        rows[5], rows[6] = rows[6], rows[5]
        self.reject(view)
        rows[5], rows[6] = rows[6], rows[5]
        rows[5][3]["decision"] = "continue"
        self.reject(view)

    def test_overflow_receipts(self):
        view = self.pack("--part-bytes", "1000")
        body = view["rows"][4][-1]
        parts = view["bodies"][body][1]
        self.assertEqual([(p["start"], p["end"]) for p in parts],
                         [(1000, 2000), (2000, 3000), (3000, 4000), (4000, 4004)])
        for field, value in (("start", 2001), ("end", 3001), ("slot", ""), ("sha256", "")):
            with self.subTest(field=field):
                old = parts[1][field]
                parts[1][field] = value
                self.reject(view)
                parts[1][field] = old
        parts.pop(1)
        self.reject(view)

    def test_dropped_part(self):
        self.pack()
        next(self.view.glob("*.txt")).unlink()
        self.cli("verify", code=1)

    def test_reference_and_type_confusion(self):
        view = self.pack()
        row = view["rows"][0]
        for ref in (-1, False, 999):
            row[-1] = ref
            self.reject(view)
        row[-1] = 0
        row[3]["id"] = "e10"
        self.reject(view)

    def test_preserves_existing_directory(self):
        self.pack()
        before = self.manifest.read_bytes()
        self.cli("pack", code=1, reason="output exists")
        self.assertEqual(self.manifest.read_bytes(), before)

    def test_private_output_even_with_permissive_umask(self):
        self.cli("pack", umask=0)
        self.assertTrue(self.manifest.exists())
        self.assertTrue(list(self.view.glob("*.txt")))
        for path in self.view.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_failed_self_check_does_not_publish_manifest(self):
        spec = importlib.util.spec_from_file_location("view_pack", CLI)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        # Simulate a faulty encoder. The real decoder must catch it before publication.
        with patch.object(module, "_chunks", lambda text, limit: iter([b"wrong"])):
            with self.assertRaisesRegex(module.InvalidView, "event mismatch"):
                module.pack(sample(), self.view, 4000)
        self.assertFalse(self.manifest.exists())

    def test_no_diagnostic_payload(self):
        self.source.write_bytes(b'{"unexpected":"synthetic-marker","unexpected":42}')
        self.cli("pack", code=1)
