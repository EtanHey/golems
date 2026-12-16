"""End-to-end tests with a synthetic publication ledger and independent oracles."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().parents[1] / "feedback-index.py"
A = [1, 1, 1, 1, 1]
B = [1, 1, 1, 1, 2]
C = [2, 1, 1, 1, 1]
D = [1, 2, 1, 1, 1]
E = [1, 1, 1, 2, 1]
F = [1, 1, 1, 3, 1]


def source(kind, rows, **extra):
    return dict(
        schema=1, kind=kind, cutoff=100, status="complete", expected=len(rows), rows=rows, **extra
    )


def publication(key, state="active"):
    return dict(
        key=key,
        state=state,
        published=1,
        targets=[dict(card=1, round=1, clip=1, duration=9000, start=1000, end=3000)],
    )


def reaction(key, kind="answer", entity=1, **extra):
    row = dict(
        key=key,
        card=1,
        round=1,
        clip=1,
        kind=kind,
        entity=entity,
        version=1,
        at=10,
        deleted=False,
        via=key[0],
        transcript=None,
    )
    return {**row, **extra}


def play(key, start=0, end=4000, at=5, **extra):
    return dict(key=key, clip=1, start=start, end=end, at=at, source="exact") | extra


def fixture():
    pubs = [
        publication(A, "superseded"),
        publication(B),
        publication(C),
        publication(D),
        publication(E, "unavailable"),
        publication(F, "deleted_attested"),
    ]
    events = [
        reaction(A),
        reaction(A, version=2, at=30),
        reaction(A, version=2, at=30, via=9),
        reaction(A, "note"),
        reaction(A, "note", version=2, at=40),
        reaction(C, "voice", transcript="available"),
        reaction(C, "voice", entity=2, transcript="pending"),
        reaction(D, "mark"),
        reaction(D, "mark", version=2, at=15, deleted=True),
    ]
    plays = [
        play(A, end=2000, at=5),
        play(A, start=1500, at=20),
        play(A, start=1500, at=20),
        play(C, source="coalesced"),
    ]
    return (
        source("manifest", pubs),
        source("publications", pubs),
        source("feedback", events, covered=[A, B, C, D]),
        source("playback", plays, covered=[A, B, C, D]),
    )


def run_cli(*inputs):
    with tempfile.TemporaryDirectory() as directory:
        args = [sys.executable, str(CLI)]
        for i, data in enumerate(inputs):
            path = Path(directory) / str(i)
            path.write_text(json.dumps(data) if isinstance(data, dict) else data)
            args.append(str(path))
        return subprocess.run(args, capture_output=True, text=True, timeout=10)


class FeedbackIndex(unittest.TestCase):
    def check_run(self, *inputs, complete=False):
        result = run_cli(*inputs)
        self.assertEqual(result.returncode, 0 if complete else 1, result.stderr)
        self.assertEqual(result.stderr, "")
        output = json.loads(result.stdout)
        self.assertEqual(output["schema"], 1)
        self.assertIs(output["complete"], complete)
        return output

    def test_join_regressions_and_totals(self):
        manifest, publications, feedback, playback = fixture()
        left = [r["key"] for r in manifest["rows"]]
        right = feedback["covered"]
        self.assertEqual(sum(k in right for k in left), 4)  # inner join loses two
        self.assertEqual(sum(k[3] == j[3] for k in left for j in right), 16)
        out = self.check_run(manifest, publications, feedback, playback)
        self.assertEqual(
            out["totals"],
            dict(
                revisions=6,
                entities=5,
                versions=8,
                mirrors=1,
                tombstones=1,
                answers=1,
                notes=1,
                marks=0,
                recordings=2,
                transcripts=1,
                feedback_measured=4,
                play_measured=3,
            ),
        )
        rows = {tuple(r["key"]): r for r in out["coverage"]}
        self.assertEqual(len(out["coverage"]), 6)
        self.assertEqual(set(rows), set(map(tuple, left)))
        a, b, c, d, e, f = (rows[tuple(k)] for k in left)
        self.assertEqual((a["state"], a["covered_ms"], a["notes"]), ("superseded", 4000, 1))
        self.assertEqual((b["answers"], b["covered_ms"]), (0, 0))
        self.assertEqual((c["recordings"], c["transcripts"], c["covered_ms"]), (2, 1, None))
        self.assertEqual((d["marks"], d["tombstones"]), (0, 1))
        self.assertEqual((e["state"], f["state"]), ("unavailable", "deleted_attested"))
        self.assertIsNone(e["answers"])
        self.assertIsNone(f["covered_ms"])
        for item in out["index"]:
            if item["key"] == A:
                self.assertEqual([v["order"] for v in item["history"]], ["after", "before"])
                self.assertEqual(item["tier"], "range")
            if item["key"] == C:
                self.assertEqual(item["tier"], "note")
                self.assertEqual(item["history"][0]["order"], "unknown")

    def test_complete_zero_and_missing_sources(self):
        m, p, f, h = fixture()
        m["rows"] = p["rows"] = [publication(B)]
        m["expected"] = p["expected"] = 1
        for feed in (f, h):
            feed.update(rows=[], expected=0, covered=[B])
        out = self.check_run(m, p, f, h, complete=True)
        self.assertEqual(out["coverage"][0]["answers"], 0)
        for length in (1, 2, 3):
            out = self.check_run(*(m, p, f, h)[:length])
            self.assertIsNone(out["coverage"][0]["covered_ms"])
        for feed in (m, p, f, h):
            feed["status"] = "capped"
            out = self.check_run(m, p, f, h)
            self.assertIn(feed["kind"] + "_capped", out["issues"])
            feed["status"] = "complete"
            feed["expected"] += 1
            self.check_run(m, p, f, h)
            feed["expected"] -= 1

    def test_unresolved_events_cannot_create_measured_zero(self):
        m, p, f, h = fixture()
        f["rows"] += [reaction([1, 1, 1, 1, None]), reaction([1, 1, 1, 7, 1]), reaction(B, round=2)]
        f["expected"] += 3
        out = self.check_run(m, p, f, h)
        self.assertEqual(out["issues"]["feedback_ambiguous"], 1)
        self.assertEqual(out["issues"]["feedback_orphan"], 1)
        self.assertEqual(out["issues"]["feedback_target"], 1)
        self.assertEqual(out["totals"]["entities"], 5)
        self.assertEqual(len(out["unresolved"]), 3)
        self.assertEqual(next(r for r in out["coverage"] if r["key"] == B)["answers"], None)

    def test_conflicting_mirrors_and_gaps_are_order_independent(self):
        m, p, f, h = fixture()
        f["rows"][2]["at"] = 35
        f["rows"][4]["version"] = 3
        out = self.check_run(m, p, f, h)
        self.assertEqual(out["issues"]["feedback_conflict"], 1)
        self.assertEqual(out["issues"]["feedback_gap"], 1)
        self.assertEqual(out["totals"]["answers"], 0)
        for feed in (m, p, f, h):
            feed["rows"].reverse()
        self.assertEqual(out, self.check_run(m, p, f, h))

    def test_no_summary_or_clock_inference(self):
        m, p, f, h = fixture()
        for evidence, at, tier, order in [
            ("latest_card", 5, "answer", "unknown"),
            ("coalesced", 5, "answer", "unknown"),
            ("exact", None, "range", "ambiguous"),
            ("exact", 10, "range", "ambiguous"),
            ("exact", 5, "range", "before"),
            ("exact", 50, "range", "after"),
        ]:
            h.update(rows=[play(A, at=at, source=evidence)], expected=1)
            out = self.check_run(m, p, f, h)
            entry = next(i for i in out["index"] if i["kind"] == "answer")
            self.assertEqual((entry["tier"], entry["history"][0]["order"]), (tier, order))

    def test_publication_replay_conflict_and_anti_join(self):
        m, p, f, h = fixture()
        p.update(
            rows=[publication(A), publication(B), publication(B), publication([3, 1, 1, 1, 1])],
            expected=4,
        )
        out = self.check_run(m, p, f, h)
        self.assertEqual(out["issues"]["publication_mismatch"], 1)
        self.assertEqual(out["issues"]["publication_missing"], 4)
        self.assertEqual(out["issues"]["publication_orphan"], 1)
        self.assertEqual(len(out["coverage"]), 6)
        self.assertEqual(sum(r["publication_match"] for r in out["coverage"]), 1)
        m["rows"] += [publication(A), publication(A)]
        m["expected"] += 2
        out = self.check_run(m, p, f, h)
        self.assertEqual(out["issues"]["manifest_conflict"], 1)
        self.assertEqual(len(out["coverage"]), 6)
        m["rows"].reverse()
        self.assertEqual(out, self.check_run(m, p, f, h))

    def test_transcript_updates_unlinked_notes_and_missing_coverage(self):
        m, p, f, h = fixture()
        f["rows"] += [
            reaction(C, "voice", version=2, entity=2, transcript="available", at=12),
            reaction(C, "voice", entity=3, transcript="missing"),
            reaction(C, "voice", entity=4, transcript="unknown"),
            reaction(B, "note", card=None, round=None, clip=None),
        ]
        f["expected"] += 4
        out = self.check_run(m, p, f, h)
        self.assertEqual(out["totals"]["recordings"], 4)
        self.assertEqual(out["totals"]["transcripts"], 2)
        self.assertNotIn("transcript_pending", out["issues"])
        self.assertEqual(out["issues"]["transcript_missing"], 1)
        self.assertEqual(out["issues"]["transcript_unknown"], 1)
        self.assertEqual(next(i for i in out["index"] if i["key"] == B)["tier"], "unknown")
        f["covered"].remove(B)
        out = self.check_run(m, p, f, h)
        self.assertIsNone(next(r for r in out["coverage"] if r["key"] == B)["notes"])

    def test_multiple_clips_and_reactions_do_not_share_evidence(self):
        m, p, f, h = fixture()
        m["rows"][0]["targets"].append(dict(card=1, round=2, clip=2, duration=5000, start=1, end=60))
        f["rows"][3].update(round=2, clip=2)
        h["rows"].extend([play(A, start=2, end=60, at=5, clip=2), play(B, end=10000)])
        h["expected"] += 2
        out = self.check_run(m, p, f, h)
        note = next(i for i in out["index"] if i["kind"] == "note")
        self.assertEqual([r["tier"] for r in note["history"]], ["note", "range"])
        self.assertEqual([r["order"] for r in note["history"]], ["unknown", "before"])
        self.assertEqual(next(r for r in out["coverage"] if r["key"] == A)["covered_ms"], 4058)
        self.assertEqual(out["issues"]["playback_duration"], 1)

    def test_complete_positive_and_capped_negative(self):
        m, p, f, h = fixture()
        m.update(rows=[publication(A)], expected=1)
        p.update(rows=[publication(A)], expected=1)
        f.update(rows=[reaction(A)], covered=[A], expected=1)
        h.update(rows=[play(A, at=30)], covered=[A], expected=1)
        out = self.check_run(m, p, f, h, complete=True)
        self.assertEqual(out["index"][0]["history"][0]["order"], "after")
        h["status"] = "capped"
        out = self.check_run(m, p, f, h)
        self.assertEqual(out["index"][0]["history"][0]["order"], "ambiguous")
        self.assertIsNone(out["coverage"][0]["covered_ms"])
        self.assertEqual(out["coverage"][0]["known_ms"], 4000)
        f.update(status="absent", rows=[], covered=[], expected=0)
        out = self.check_run(m, p, f, h)
        self.assertIsNone(out["coverage"][0]["answers"])
        self.assertEqual(out["issues"]["feedback_absent"], 1)

    def test_temporal_and_schema_errors(self):
        m, p, f, h = fixture()
        f["rows"][0]["at"] = 0
        out = self.check_run(m, p, f, h)
        self.assertEqual(out["issues"]["feedback_prepublication"], 1)
        for mutation in (
            dict(cutoff=101),
            dict(schema=True),
            dict(expected=False),
            dict(covered=[A, A]),
            dict(rows=[play(A, at=101)]),
        ):
            self.assertEqual(run_cli(m, p, f, h | mutation).returncode, 2)
        duplicate = json.dumps(m).replace("{", '{"schema": 1,', 1)
        self.assertEqual(run_cli(duplicate).returncode, 2)

    def test_missing_clip_preserves_only_the_measured_subtotal(self):
        m, p, f, h = fixture()
        m["rows"][0]["targets"].append(dict(card=1, round=2, clip=2, duration=5000, start=1, end=60))
        h["rows"].append(play(A, clip=2, start=None, end=None, at=None, source="unavailable"))
        h["expected"] += 1
        out = self.check_run(m, p, f, h)
        row = next(r for r in out["coverage"] if r["key"] == A)
        self.assertEqual((row["clips_total"], row["clips_measured"]), (2, 1))
        self.assertEqual((row["covered_ms"], row["known_ms"]), (None, 4000))
        self.assertEqual(row["target_tiers"], {"range": 1, "unknown": 1})

    def test_seek_and_gap_never_cover_target(self):
        m, p, f, h = fixture()
        h.update(
            rows=[
                play(A, end=2000),
                play(A, start=2001),
                play(A, start=2000, end=2000, source="seek"),
                play(B),
            ],
            expected=4,
        )
        out = self.check_run(m, p, f, h)
        rows = {tuple(r["key"]): r for r in out["coverage"]}
        self.assertEqual(rows[tuple(A)]["target_tiers"], {"answer": 1})
        self.assertEqual(rows[tuple(A)]["covered_ms"], 3999)
        self.assertEqual(rows[tuple(B)]["target_tiers"], {"range": 1})
        self.assertEqual(rows[tuple(B)]["answers"], 0)

    def test_same_entity_numbers_in_distinct_namespaces(self):
        m, p, f, h = fixture()
        owner = [1, 1, 2, 1, 1]
        keys = [A, B, C, D, owner]
        m.update(rows=[publication(k) for k in keys], expected=5)
        p.update(rows=[publication(k) for k in keys], expected=5)
        f.update(rows=[reaction(k) for k in keys], expected=5, covered=keys)
        h.update(rows=[], expected=0, covered=keys)
        out = self.check_run(m, p, f, h, complete=True)
        self.assertEqual(out["totals"]["answers"], 5)
        self.assertEqual(out["totals"]["mirrors"], 0)
        self.assertTrue(all(r["answers"] == 1 for r in out["coverage"]))

    def test_rejects_text_without_echo(self):
        m, p, f, h = fixture()
        marker = "unexpected string"
        for extra in (
            dict(body=marker),
            dict(entity=marker),
            dict(kind=marker),
            dict(transcript=marker),
            dict(at=True),
            dict(via=0),
        ):
            f["rows"][0] = reaction(A, **extra) if "kind" not in extra else reaction(A, marker)
            result = run_cli(m, p, f, h)
            self.assertEqual((result.returncode, result.stdout), (2, ""))
            self.assertNotIn(marker, result.stderr)
        for invalid in (marker, '{"schema":1,"schema":1}', "[]"):
            self.assertEqual(run_cli(invalid).returncode, 2)


if __name__ == "__main__":
    unittest.main()
