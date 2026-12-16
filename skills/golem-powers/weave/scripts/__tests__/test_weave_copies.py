"""Synthetic controls for decoded copy planning."""

import gzip
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import weave_copies as copies  # noqa: E402

sys.path.pop(0)


def sample(source, sequence, family="tree"):
    return {
        "source": source,
        "lineage": {"status": "proven", "id": family},
        "events": [{"step": token} for token in sequence],
    }


class CopyTests(unittest.TestCase):
    def check_coverage(self, inputs):
        plan = copies.plan_copies(inputs)
        self.assertEqual(plan, copies.plan_copies(inputs[::-1]))
        self.assertEqual(plan, copies.plan_copies(inputs[:1] + inputs))
        by_name = {row["source"]: row for row in inputs}

        # Each event occurrence is identified by its full path, even when
        # two branches have identical events after their first difference.
        def path(source, index):
            row = by_name[source]
            events = json.dumps(row["events"][: index + 1], sort_keys=True)
            return row["lineage"]["id"], events

        expected = {
            (source, index): path(source, index)
            for source, row in by_name.items()
            for index in range(len(row["events"]))
        }
        actual, primaries = [], []
        for span in plan["ranges"]:
            self.assertLess(span["start"], span["end"])
            self.assertIn(span["primary"], span["sources"])
            for index in range(span["start"], span["end"]):
                key = path(span["primary"], index)
                self.assertEqual(span["lineage"], key[0])
                primaries.append(key)
                for source in span["sources"]:
                    actual.append(((source, index), key))
        self.assertCountEqual(actual, expected.items())
        self.assertCountEqual(primaries, set(expected.values()))
        return plan["ranges"]

    def test_equal_and_prefix_extension(self):
        spans = self.check_coverage(
            [sample("a", "ab"), sample("b", "ab"), sample("c", "abcd")]
        )
        self.assertEqual(
            [(r["start"], r["end"], r["primary"], r["sources"]) for r in spans],
            [(0, 2, "c", ["a", "b", "c"]), (2, 4, "c", ["c"])],
        )

    def test_same_size_divergent_tails_and_later_repetition(self):
        a, b = sample("a", "abxz"), sample("b", "abyz")
        self.assertEqual(len(json.dumps(a)), len(json.dumps(b)))
        self.assertEqual(len(self.check_coverage([a, b])), 3)

    def test_decoded_mirror_can_extend_the_larger_plain_file(self):
        plain = sample("plain", "a" * 50)
        mirror = sample("mirror.gz", "a" * 51)
        compressed = gzip.compress(json.dumps(mirror["events"]).encode())
        self.assertLess(len(compressed), len(json.dumps(plain["events"])))
        mirror["events"] = json.loads(gzip.decompress(compressed))
        spans = self.check_coverage([plain, mirror])
        self.assertEqual([s["primary"] for s in spans], ["mirror.gz"] * 2)

    def test_multiple_forks_empty_and_separate_lineages(self):
        self.check_coverage(
            [
                sample(str(i), seq)
                for i, seq in enumerate(
                    ["", "a", "abb", "abbc", "abbd", "abc", "z", "zz", "abbc"]
                )
            ]
            + [sample("other", "abb", "second")]
        )

    def test_uncertain_lineage_never_supplies_coverage(self):
        proven = sample("p", "abc")
        unknown = [
            {"source": str(i), "lineage": value, "events": proven["events"]}
            for i, value in enumerate(
                [
                    None,
                    "tree",
                    {},
                    {"status": "ambiguous", "id": "tree"},
                    {"status": "proven", "id": " "},
                ]
            )
        ]
        unknown.append({"source": "missing", "events": proven["events"]})
        result = copies.plan_copies([proven] + unknown)
        self.assertEqual(result["unresolved"], sorted(row["source"] for row in unknown))
        self.assertEqual(result["ranges"], copies.plan_copies([proven])["ranges"])
        self.assertEqual(result, copies.plan_copies(unknown[::-1] + [proven]))

    def test_event_keys_are_unordered_but_types_and_arrays_matter(self):
        inputs = [sample(str(i), []) for i in range(4)]
        inputs[0]["events"] = [{"a": True, "b": [1, 2]}]
        inputs[1]["events"] = [{"b": [1, 2], "a": True}]
        inputs[2]["events"] = [{"a": 1, "b": [1, 2]}]
        inputs[3]["events"] = [{"b": [2, 1], "a": True}]
        self.assertEqual(len(self.check_coverage(inputs)), 3)

    def test_cli_rejects_duplicate_fields_and_input_overwrite(self):
        cmd = [sys.executable, str(SCRIPTS / "weave_copies.py")]
        duplicate = b'[{"source":"a","events":[1],"events":[]}]'
        error = subprocess.run(cmd + ["-"], input=duplicate, capture_output=True)
        self.assertEqual(error.returncode, 2)
        self.assertFalse(error.stdout)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rows.json"
            original = json.dumps([sample("a", "xy")])
            path.write_text(original)
            error = subprocess.run(cmd + [path, "-o", path], capture_output=True)
            self.assertEqual(error.returncode, 2)
            self.assertEqual(path.read_text(), original)

    def test_no_recursion_limit_on_event_count(self):
        spans = copies.plan_copies([sample("long", "x" * 2500)])["ranges"]
        self.assertEqual(len(spans), 1)
        self.assertEqual(spans[0]["end"], 2500)

    def test_conflicting_replay_and_invalid_events_fail_closed(self):
        for bad in [
            [sample("a", "a"), sample("a", "b")],
            [sample("a", [float("nan")])],
            [sample("", "")],
            [{"source": "b", "events": "abc"}],
            {},
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                copies.plan_copies(bad)

    def test_interrupted_publication_and_cli_replay(self):
        rows = [sample("a", "ab"), sample("b", "ac")]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "plan.json"
            output.write_text("previous")
            with patch.object(copies.os, "replace", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    copies.write_plan(output, copies.plan_copies(rows))
            self.assertEqual(output.read_text(), "previous")
            self.assertEqual(list(output.parent.iterdir()), [output])
            cmd = [
                sys.executable,
                str(SCRIPTS / "weave_copies.py"),
                "-",
                "-o",
                str(output),
            ]
            for batch in (rows, rows[::-1] + rows):
                subprocess.run(cmd, input=json.dumps(batch), text=True, check=True)
                self.assertEqual(
                    json.loads(output.read_text()), copies.plan_copies(rows)
                )
                if batch == rows:
                    original = output.read_bytes()
                self.assertEqual(output.read_bytes(), original)
            error = subprocess.run(cmd, input=b'[{"broken":', capture_output=True)
            self.assertEqual(error.returncode, 2)
            self.assertNotIn(b"broken", error.stderr)
            self.assertEqual(output.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
