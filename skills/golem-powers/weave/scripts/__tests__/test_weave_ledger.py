"""Fail-first receipt accounting through the real ledger CLI (no mocked ledger)."""
from __future__ import annotations

import copy
import json
import os
import runpy
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from env_redact import RedactedEnv


LEDGER = Path(os.environ.get(
    "WEAVE_LEDGER_UNDER_TEST", str(Path(__file__).resolve().parents[1] / "weave-ledger.py")
))


def receipt(kind="merged-pr", artifact="https://github.com/example/project/pull/1"):
    return dict(kind=kind, state="merged" if kind == "merged-pr" else "installed",
                artifact=artifact, proof="proofs/applied-change.txt", verified=True,
                check=dict(executed=True, result="passed"))


def row(name, disposition="PR-FIX", **extra):
    return dict(id=name, title=name, disposition=disposition, **extra)


GUARD = dict(kind="test", artifact="https://github.com/example/project/pull/2",
             failed_before=True, passes_after=True)
NO_GUARD = dict(reason="Judgment call; no observable output", date="2026-12-24", by="lead")


def without(item, field):
    return {k: v for k, v in item.items() if k != field}


# Each leaves skill text open; the word is what the report must name.
BAD_EVIDENCE = [
    ({}, "neither"), (dict(guard=None, no_guard=None), "neither"),
    (dict(guard=GUARD, no_guard=NO_GUARD), "both"),
    (dict(guard="yes"), "guard"), (dict(no_guard="none possible"), "no_guard"),
    *[(dict(guard=without(GUARD, f)), f) for f in GUARD],
    *[(dict(no_guard=without(NO_GUARD, f)), f) for f in NO_GUARD],
    *[(dict(guard=dict(GUARD, **{f: v})), f) for f, v in (
        ("kind", "prose"), ("kind", ["test"]), ("artifact", " "), ("artifact", 7),
        ("artifact", "https://example.com/notes"), ("artifact", "../other/check.py"),
        ("artifact", "/abs/check.py"), ("artifact", "skills/a/SKILL.md"), ("artifact", "docs/a.MD "), ("failed_before", "true"), ("failed_before", False),
        ("failed_before", 1), ("passes_after", "true"), ("passes_after", False))],
    *[(dict(no_guard=dict(NO_GUARD, **{f: v})), f) for f, v in (
        ("reason", "  "), ("reason", ["x"]), ("by", ""), ("by", None), ("date", "2026-02-30"),
        ("date", "20261224"), ("date", "2026-12-24T10:00"), ("date", 20261224), ("date", ""))],
]


class LedgerCLI(unittest.TestCase):
    def ledger(self, rows, *, strict=False):
        with tempfile.TemporaryDirectory(prefix="weave-ledger-test-") as scratch:
            root = Path(scratch)
            findings = root / "findings"
            findings.mkdir()
            (findings / "session.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in rows)
            )
            command = [sys.executable, str(LEDGER), "--findings-dir", str(findings),
                       "--out-dir", str(root / "out"), "--tokens", "1000"]
            result = subprocess.run(command + (["--strict"] if strict else []),
                                    text=True, capture_output=True, env={})
            self.assertEqual(result.returncode, 2 if strict else 0,
                             result.stdout + result.stderr)
            self.stdout = result.stdout
            self.report = (root / "out" / "ACTION-LEDGER.md").read_text()
            return json.loads((root / "out" / "ledger.json").read_text())

    def test_proposed_dispositions_stay_open(self):
        for disposition in ("SKILL-EDIT", "SKILL-NEW", "MERGED-PR", "PR-FILED", "PR-FIX"):
            with self.subTest(disposition=disposition):
                metrics = self.ledger([row("proposed", disposition)])["metrics"]
                self.assertEqual(metrics["converged"], 0)
                self.assertEqual(metrics["open"], 1)

    def test_verified_merged_and_installed_receipts_converge(self):
        for kind in ("merged-pr", "installed-artifact"):
            with self.subTest(kind=kind):
                metrics = self.ledger([row("applied", applied_receipt=receipt(kind))])["metrics"]
                self.assertEqual(metrics["converged"], 1)
                self.assertEqual(metrics["open"], 0)
                self.assertEqual(metrics["tokens_per_converted_finding"], 1000)

    def test_applied_state_is_separate_from_proposed_disposition(self):
        for disposition in ("FOLLOW-UP", "FOLLOW-UP-FILED", "DEEP-RESEARCH"):
            with self.subTest(disposition=disposition):
                metrics = self.ledger([row("applied", disposition,
                                           applied_receipt=receipt())])["metrics"]
                self.assertEqual(metrics["converged"], 1)

    def test_title_dedup_preserves_applied_receipt_in_either_order(self):
        proposal = row("same", importance=10)
        applied = row("same", importance=5, applied_receipt=receipt())
        for rows in ([proposal, applied], [applied, proposal]):
            with self.subTest(rows=rows):
                metrics = self.ledger(rows)["metrics"]
                self.assertEqual((metrics["raw"], metrics["deduped"], metrics["converged"]),
                                 (2, 1, 1))

    def test_incomplete_or_unexecuted_receipts_stay_open(self):
        invalid = [None, "merged", {}, dict(receipt(), verified=False),
                   dict(receipt(), verified="true"), dict(receipt(), state="proposed"),
                   dict(receipt(), artifact=""), dict(receipt(), proof=" "),
                   dict(receipt(), kind="proposal"), dict(receipt(), check=None)]
        invalid += [dict(receipt(), check=c) for c in (
            {}, dict(executed=False, result="passed"), dict(executed="true", result="passed"),
            dict(executed=True, result="skipped"), dict(executed=True, result="failed"),
            dict(executed=True, result="not-run"))]
        for missing in ("verified", "state", "proof", "artifact", "check", "kind"):
            item = receipt()
            del item[missing]
            invalid.append(item)
        for item in invalid:
            with self.subTest(receipt=item):
                metrics = self.ledger([row("unproved", applied_receipt=item)])["metrics"]
                self.assertEqual((metrics["converged"], metrics["open"]), (0, 1))

    def test_shared_receipt_counts_each_finding_and_preserves_denominators(self):
        applied = receipt()
        rows = [row("proposed"), row("applied", applied_receipt=applied),
                row("duplicate", applied_receipt=copy.deepcopy(applied)),
                row("skipped", applied_receipt=dict(receipt(),
                    check=dict(executed=True, result="skipped"))),
                row("rejected", "REJECTED", reason="Out of scope"), row("confirmed", "KEEP")]
        metrics = self.ledger(rows)["metrics"]
        self.assertEqual(metrics["by_conversion_class"],
                         dict(open=2, converged=2, dropped=1, confirm=1))
        self.assertEqual((metrics["deduped"], metrics["actionable"]), (6, 5))
        self.assertEqual(metrics["conversion_to_change_strict"], 0.3333)
        self.assertEqual(metrics["conversion_to_change"], 0.3333)
        self.assertEqual(metrics["conversion_to_change_actionable"], 0.4)
        self.assertEqual(metrics["receipts_covering_multiple_findings"], 1)

    def test_one_pr_receipt_certifies_three_findings(self):
        metrics = self.ledger([
            row(name, applied_receipt=receipt()) for name in ("one", "two", "three")
        ])["metrics"]
        self.assertEqual((metrics["converged"], metrics["dropped"]), (3, 0))
        self.assertEqual(metrics["receipts_covering_multiple_findings"], 1)
        self.assertEqual(metrics["conversion_to_change"], 1.0)

    def test_duplicate_identity_ignores_proof_and_disposition(self):
        first = receipt()
        second = dict(receipt(), proof="proofs/another-check.txt")
        metrics = self.ledger([row("one", "MERGED-PR", applied_receipt=first),
                               row("two", "PR-FIX", applied_receipt=second)])["metrics"]
        self.assertEqual(metrics["converged"], 2)
        self.assertEqual(metrics["receipts_covering_multiple_findings"], 1)

    def test_invalid_receipt_does_not_reserve_duplicate_identity(self):
        metrics = self.ledger([
            row("skipped", applied_receipt=dict(receipt(), check=dict(executed=False, result="passed"))),
            row("applied", applied_receipt=receipt())])["metrics"]
        self.assertEqual((metrics["converged"], metrics["open"]), (1, 1))
        self.assertEqual(metrics["receipts_covering_multiple_findings"], 0)

    def test_missing_disposition_fails_only_in_strict_mode(self):
        missing = without(row("missing"), "disposition")
        explicit = row("explicit", "FOLLOW-UP")
        self.assertEqual(self.ledger([missing])["findings"][0]["disposition"], "FOLLOW-UP")
        doc = self.ledger([missing, explicit], strict=True)
        self.assertEqual(doc["violations"], [["missing-disposition", "missing", None]])

    def test_existing_routing_violations_still_fail_strict(self):
        document = self.ledger([row("unknown", "UNRECOGNIZED"), row("no-reason", "REJECTED")],
                               strict=True)
        self.assertEqual(document["metrics"]["disposition_violations"], 2)

    def test_confirmations_and_drops_do_not_convert_with_a_receipt(self):
        metrics = self.ledger([row("keep", "KEEP", applied_receipt=receipt()),
                               row("drop", "PARKED", reason="Deferred", applied_receipt=receipt())])["metrics"]
        self.assertEqual(metrics["converged"], 0)
        self.assertEqual((metrics["confirmations"], metrics["dropped"]), (1, 1))
        self.assertEqual(metrics["receipts_covering_multiple_findings"], 0)


    def test_skill_text_with_a_receipt_alone_stays_open(self):
        for disposition in ("SKILL-EDIT", "SKILL-NEW"):
            for kind in ("merged-pr", "installed-artifact"):
                with self.subTest(disposition=disposition, kind=kind):
                    doc = self.ledger([row("one", disposition, applied_receipt=receipt(kind))])
                    metrics = doc["metrics"]
                    self.assertEqual((metrics["converged"], metrics["open"]), (0, 1))
                    self.assertEqual(metrics["skill_text_held_open"], 1)
                    self.assertIn("neither", doc["findings"][0]["held_open"])

    def test_guard_and_dated_reason_close_and_are_reported_apart(self):
        doc = self.ledger([
            row("guarded", "SKILL-EDIT", applied_receipt=dict(receipt(), guard=GUARD)),
            row("path", "SKILL-NEW", applied_receipt=dict(
                receipt(), guard=dict(GUARD, kind="lint", artifact="scripts/tests/check.py"))),
            row("reasoned", "SKILL-EDIT", applied_receipt=dict(receipt(), no_guard=NO_GUARD)),
            row("code", applied_receipt=receipt()),
            row("bare", "SKILL-EDIT", applied_receipt=receipt()),
            row("proposed", "SKILL-EDIT", applied_receipt=dict(receipt(), verified=False, guard=GUARD))])
        metrics = doc["metrics"]
        self.assertEqual((metrics["converged"], metrics["open"]), (4, 2))
        self.assertEqual((metrics["closed_with_guard"], metrics["closed_with_dated_reason"],
                          metrics["skill_text_held_open"]), (2, 1, 1))
        guarded, rest = self.report.split("### Closed with a dated reason")
        reasoned, held = rest.split("### Applied but held open")
        self.assertIn("- guarded: test | https://github.com/example/project/pull/2", guarded)
        self.assertIn("- path: lint | scripts/tests/check.py", guarded)
        self.assertIn("- reasoned: Judgment call; no observable output (2026-12-24, lead)", reasoned)
        self.assertIn("- bare: skill text only", held)

    def test_build_says_it_cannot_see_pr_files(self):
        metrics = self.ledger([row("one", applied_receipt=receipt())])["metrics"]
        self.assertIs(metrics["pr_files_checked"], False)
        self.assertIn("PR files not checked", self.report)
        self.assertIn("PR files not checked", self.stdout)

    def test_title_dedup_keeps_the_copy_with_the_guard(self):
        bare = row("same", "SKILL-EDIT", importance=10, applied_receipt=receipt())
        for extra in (dict(guard=GUARD), dict(no_guard=NO_GUARD)):
            closes = row("same", "SKILL-EDIT", importance=5, applied_receipt=dict(receipt(), **extra))
            for rows in ([bare, closes], [closes, bare]):
                with self.subTest(rows=rows):
                    metrics = self.ledger(rows)["metrics"]
                    self.assertEqual((metrics["deduped"], metrics["converged"]), (1, 1))

    def test_final_keep_cannot_close_a_skill_duplicate(self):
        bare = row("same", "SKILL-EDIT", importance=10, applied_receipt=receipt())
        other = row("same", "SKILL-EDIT", importance=5, fable_final_disposition="KEEP",
                    applied_receipt=dict(receipt(), guard=GUARD))
        for rows in ([bare, other], [other, bare]):
            with self.subTest(first=rows[0]["importance"]):
                metrics = self.ledger(rows)["metrics"]
                self.assertEqual((metrics["open"], metrics["actionable"], metrics["confirmations"]),
                                 (1, 1, 0))

    def test_only_convertible_final_labels_can_supply_a_guard(self):
        bare = row("same", "SKILL-EDIT", importance=10, applied_receipt=receipt())
        for final, closes in (("PARKED", 0), ("UNKNOWN", 0), (["KEEP"], 0),
                              ("FOLLOW-UP", 1), ("PR-FIX", 1)):
            with self.subTest(final=final):
                other = row("same", "SKILL-EDIT", importance=5, fable_final_disposition=final,
                            applied_receipt=dict(receipt(), guard=GUARD))
                metrics = self.ledger([bare, other])["metrics"]
                self.assertEqual((metrics["skill_text_held_open"], metrics["converged"]),
                                 (1 - closes, closes))

    def test_title_dedup_does_not_swap_in_another_label(self):
        bare = row("same", "SKILL-EDIT", importance=10, applied_receipt=receipt())
        for other in (row("same", "PR-FIX", importance=5, applied_receipt=receipt()),
                      row("same", "KEEP", importance=5, applied_receipt=receipt()),
                      row("same", "PR-FIX", importance=5, prior_labels=["SKILL-EDIT"],
                          applied_receipt=dict(receipt(), guard=GUARD))):
            for rows in ([bare, other], [other, bare]):
                with self.subTest(rows=rows):
                    self.assertEqual(self.ledger(rows)["metrics"]["open"], 1)


class RescoreCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="weave-rescore-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        gh = self.bin / "gh"
        gh.write_text(f"#!{sys.executable}\nimport json, sys\nfrom pathlib import Path\n"
                      f"root=Path({str(self.root)!r})\n"
                      "if sys.argv[1:3] == ['repo', 'view']:\n"
                      " print(json.dumps({'defaultBranchRef': {'name': 'master'}}))\n"
                      "else:\n"
                      " with (root/'calls').open('a') as out: out.write('x')\n"
                      " print((root/'answer.json').read_text())\n")
        gh.chmod(0o755)
        self.answer()

    def answer(self, state="MERGED", sha="a" * 40, base="master", **files):
        (self.root / "answer.json").write_text(json.dumps(dict(state=state, mergeCommit=dict(oid=sha), baseRefName=base, **files)))

    def score(self, rows, entries=(), late=(), offline=True, ok=True, findings_dir=None):
        paths = []
        for name, content in (("rows", rows), ("late", late), ("landings", entries)):
            directory = findings_dir if findings_dir is not None and name != "landings" else self.root
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / (name + ".jsonl")
            path.write_text("".join(json.dumps(r) + "\n" for r in content))
            paths.append(path)
        before = [p.read_bytes() for p in paths]
        command = [sys.executable, str(LEDGER), "rescore", "--rows", str(paths[0]),
                   "--rows", str(paths[1]), "--landings", str(paths[2]), "--out", str(self.root / "out")]
        result = subprocess.run(command + (["--offline"] if offline else []), text=True,
                                capture_output=True,
                                env=RedactedEnv({"PATH": str(self.bin)}))
        self.assertEqual([p.read_bytes() for p in paths], before)
        if not ok:
            self.assertNotEqual(result.returncode, 0)
            return result
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual({p.name for p in (self.root / "out").iterdir()}, {"convergence.json", "CONVERGENCE.md"})
        self.stdout = result.stdout
        self.report = (self.root / "out/CONVERGENCE.md").read_text()
        return json.loads((self.root / "out/convergence.json").read_text())

    def live_receipt(self, **extra):
        return dict(receipt(), proof="https://github.com/example/project/commit/" + "a" * 40, **extra)

    def test_malformed_evidence_stays_open_in_build_and_rescore(self):
        rows = [row(f"r{n}", "SKILL-EDIT", applied_receipt=dict(receipt(), **extra))
                for n, (extra, _) in enumerate(BAD_EVIDENCE)]
        findings = LedgerCLI.ledger(self, rows)["findings"]
        rescored = self.score(rows)["rows"]
        self.assertEqual((len(findings), len(rescored)), (len(rows), len(rows)))
        for (extra, word), built, scored in zip(BAD_EVIDENCE, findings, rescored):
            with self.subTest(evidence=extra):
                self.assertEqual((built["conversion_class"], scored["state"]), ("open", "open"))
                self.assertIn(word, built["held_open"])
                self.assertEqual(scored["reason"], built["held_open"])
                self.assertIn(f"- {built['id']}: {built['held_open']}", self.report)

    def test_final_confirmation_controls_guard_totals_in_both_directions(self):
        for first, final, expected in [("SKILL-EDIT", "KEEP", 0), ("KEEP", "SKILL-EDIT", 1)]:
            rows = [row("one", first, fable_final_disposition=final, applied_receipt=dict(receipt(), guard=GUARD))]
            built = LedgerCLI.ledger(self, rows)
            scored = self.score(rows)
            self.assertEqual(built["findings"][0]["disposition"], first)
            self.assertEqual(built["metrics"]["actionable"], expected)
            self.assertEqual(built["metrics"]["converged"], expected)
            for report in (built, scored):
                self.assertEqual(report["metrics"]["closed_with_guard"], expected)

    def test_invalid_or_unreasoned_final_labels_still_fail_strict(self):
        rows = [row("invalid", fable_final_disposition=["KEEP"], applied_receipt=receipt()),
                row("drop", fable_final_disposition="PARKED"),
                row("original", "REJECTED", fable_final_disposition="KEEP")]
        metrics = LedgerCLI.ledger(self, rows, strict=True)["metrics"]
        self.assertEqual(metrics["disposition_violations"], 3)
        self.assertEqual((metrics["open"], metrics["dropped"], metrics["confirmations"]), (1, 1, 1))

    def test_all_final_dispositions_with_and_without_updates(self):
        rows = []
        for label in runpy.run_path(str(LEDGER))["DISPOSITION_CLASS"]:
            fields = dict(fable_final_disposition=label, reason="Reviewed",
                          applied_receipt=dict(receipt(), guard=GUARD))
            rows.append(row(label, "KEEP", **fields))
            rows.append(row("late-" + label, "KEEP", track="original"))
            rows.append(dict(id="update-" + label, update=True, base_row_id="late-" + label, **fields))
        doc = LedgerCLI.ledger(self, rows)
        states = dict(converged="landed", confirm="excluded", dropped="rejected", open="open")
        built = {r["id"]: states[r["conversion_class"]] for r in doc["findings"]}
        scored = {r["id"]: r["state"] for r in self.score(rows)["rows"]}
        self.assertEqual(built["SKILL-NEW"], "landed")
        self.assertEqual(built, scored)
        self.assertEqual(doc["metrics"]["raw"], len(rows))
        self.assertEqual(doc["metrics"]["by_track"]["original"], len(rows) // 3)

    def test_build_retains_replaced_skill_label(self):
        rows = [row("one", "SKILL-NEW", applied_receipt=receipt()),
                dict(id="edit", update=True, base_row_id="one", disposition="PR-FIX")]
        finding, = LedgerCLI.ledger(self, rows)["findings"]
        self.assertEqual(finding["disposition"], "PR-FIX")
        self.assertEqual(finding["conversion_class"], "open")
        self.assertTrue(finding["held_open"])

    def test_build_and_rescore_agree_on_the_same_rows(self):
        def applied(**extra):
            return dict(receipt(), **extra)
        rows = [row("bare", "SKILL-EDIT", applied_receipt=applied()),
                row("guard", "SKILL-NEW", applied_receipt=applied(guard=GUARD)),
                row("reason", "SKILL-EDIT", applied_receipt=applied(no_guard=NO_GUARD)),
                row("code", applied_receipt=applied()),
                row("follow", "FOLLOW-UP", applied_receipt=applied()),
                row("no-receipt", "SKILL-EDIT"),
                row("became-skill", "PR-FIX", fable_final_disposition="SKILL-EDIT", applied_receipt=applied()),
                row("became-fix", "SKILL-EDIT", fable_final_disposition="PR-FIX", applied_receipt=applied()),
                row("recorded", "PR-FIX", applied_receipt=applied(files_scope="text-only"))]
        doc = LedgerCLI.ledger(self, rows)
        built = {r["id"]: {"converged": "landed"}.get(r["conversion_class"], "open") for r in doc["findings"]}
        rescored = self.score(rows)
        self.assertEqual(built, {r["id"]: r["state"] for r in rescored["rows"]})
        self.assertEqual({k for k, v in built.items() if v == "open"},
                         {"bare", "no-receipt", "became-skill", "became-fix"})
        for name in ("closed_with_guard", "closed_with_dated_reason", "skill_text_held_open"):
            self.assertEqual(doc["metrics"][name], rescored["metrics"][name])

    def everywhere(self, rows):
        """Score one set of rows by build, offline and live: {mode: (states, metrics, report)}."""
        self.answer(files=[dict(path="a.py")], changedFiles=1)
        doc = LedgerCLI.ledger(self, rows)
        out = dict(build=({r["id"]: {"converged": "landed"}.get(r["conversion_class"], r["conversion_class"])
                           for r in doc["findings"]}, doc["metrics"], self.report))
        for mode in ("offline", "live"):
            doc = self.score(rows, offline=mode == "offline")
            out[mode] = ({r["id"]: r["state"] for r in doc["rows"]}, doc["metrics"], self.report)
        return out

    def test_skill_edit_relabelled_by_its_final_label_stays_open(self):
        (self.root / "proof.txt").write_text("ok")
        for final in ("MERGED-PR", "PR-FIX", "FOLLOW-UP"):
            for applied in (self.live_receipt(), dict(receipt("installed-artifact"), proof="proof.txt")):
                bare = row("bare", "SKILL-EDIT", fable_final_disposition=final, applied_receipt=applied)
                closes = dict(bare, id="closes", title="closes", applied_receipt=dict(applied, guard=GUARD))
                for mode, (states, metrics, _) in self.everywhere([bare, closes]).items():
                    with self.subTest(final=final, kind=applied["kind"], mode=mode):
                        self.assertEqual(states, dict(bare="open", closes="landed"))
                        self.assertEqual(metrics["skill_text_held_open"], 1)

    def test_update_cannot_drop_the_skill_label(self):
        self.answer(files=[dict(path="a.py")], changedFiles=1)
        def update(n, **extra):
            return dict(id=f"u{n}", update=True, base_row_id="one", **extra)
        base = row("one", "SKILL-EDIT", applied_receipt=self.live_receipt())
        final = dict(row("one", fable_final_disposition="SKILL-NEW"), applied_receipt=self.live_receipt())
        for rows, late in ((base, [update(1, disposition="PR-FIX")]),
                           (base, [update(1, disposition="PR-FIX"), update(2, disposition="MERGED-PR")]),
                           (base, [update(1, disposition="PR-FIX", prior_labels=[])]),
                           (final, [update(1, fable_final_disposition="PR-FIX")])):
            for offline in (True, False):
                with self.subTest(late=late, offline=offline):
                    self.assertEqual(self.score([rows], late=late, offline=offline)["counts"]["open"], 1)
                    guarded = [*late, update(3, applied_receipt=self.live_receipt(guard=GUARD))]
                    self.assertEqual(self.score([rows], late=guarded, offline=offline)["counts"]["landed"], 1)

    def test_title_dedup_does_not_hide_a_different_finding(self):
        def copy(name, title, importance, **extra):
            return dict(row(name, "SKILL-EDIT", importance=importance,
                            applied_receipt=self.live_receipt(**extra)), title=title)
        bare = copy("a", "x" * 50 + " A", 9)
        for title, built in (("x" * 50 + " B", dict(a="open", b="landed")),
                             ("X" * 50 + " a ", dict(b="landed"))):
            closes = copy("b", title, 1, guard=GUARD)
            for rows in ([bare, closes], [closes, bare]):
                with self.subTest(title=title, first=rows[0]["id"]):
                    result = self.everywhere(rows)
                    self.assertEqual(result["build"][0], built)
                    metrics = result["build"][1]
                    self.assertEqual((metrics["open"], metrics["converged"]), (len(built) - 1, 1))
                    for mode in ("offline", "live"):
                        self.assertEqual(result[mode][0], dict(a="open", b="landed"))

    def test_input_files_scope_is_ignored(self):
        (self.root / "proof.txt").write_text("ok")
        for scope in ("other", "text-only"):
            rows = [row("installed", files_scope=scope, applied_receipt=dict(
                        receipt("installed-artifact"), proof="proof.txt", files_scope=scope)),
                    row("merged", files_scope=scope, applied_receipt=self.live_receipt(files_scope=scope))]
            for mode, (states, metrics, report) in self.everywhere(rows).items():
                with self.subTest(scope=scope, mode=mode):
                    self.assertEqual(states, dict(installed="landed", merged="landed"))
                    if mode == "live":
                        self.assertEqual(metrics["landed_with_unknown_files"], 1)
                        self.assertIn("unknown: installed", report)
            landed = self.score([row("one", files_scope=scope)], [dict(id="one", applied_receipt=rows[0]["applied_receipt"])],
                                offline=False)
            self.assertNotIn("files_scope", landed["rows"][0])
            self.assertEqual((landed["counts"]["landed"], landed["metrics"]["landed_with_unknown_files"]), (1, 1))

    def test_stale_derived_fields_are_cleared(self):
        for stale in (dict(closed_by="guard"), dict(closed_by="dated-reason"), dict(held_open="old reason"),
                      dict(prior_labels=["SKILL-NEW"])):
            for applied in (self.live_receipt(), self.live_receipt(guard=GUARD)):
                rows = [row("keep", "KEEP", applied_receipt=applied, **stale),
                        row("dropped", "REJECTED", reason="Covered", applied_receipt=applied, **stale),
                        row("unknown", "MERGED", applied_receipt=applied, **stale),
                        row("code", applied_receipt=applied, **stale)]
                for mode, (states, metrics, _) in self.everywhere(rows).items():
                    with self.subTest(stale=stale, mode=mode):
                        self.assertEqual((states["code"], states["unknown"]), ("landed", "open"))
                        self.assertEqual((metrics["closed_with_guard"], metrics["closed_with_dated_reason"],
                                          metrics["skill_text_held_open"]), (0, 0, 0))

    def test_unhashable_disposition_is_a_violation_in_build(self):
        for disposition in (["SKILL-EDIT"], {"kind": "PR-FIX"}):
            with self.subTest(disposition=disposition):
                doc = LedgerCLI.ledger(self, [row("one", disposition, applied_receipt=receipt())], strict=True)
                self.assertEqual((doc["metrics"]["open"], doc["violations"][0][0]), (1, "unknown-disposition"))

    def test_landing_receipt_carries_the_guard(self):
        rows = [row("one", "SKILL-EDIT", applied_receipt=receipt())]
        doc = self.score(rows, [dict(id="one", applied_receipt=self.live_receipt(guard=GUARD))], offline=False)
        self.assertEqual((doc["counts"]["landed"], doc["metrics"]["closed_with_guard"]), (1, 1))
        self.assertIn("- one: test | ", self.report)

    def test_live_md_only_pr_is_held_under_any_converting_label(self):
        self.answer(files=[dict(path="skills/a/SKILL.md"), dict(path="README.MD")], changedFiles=2)
        for disposition in ("PR-FIX", "MERGED-PR", "PR-FILED", "FOLLOW-UP", "DEEP-RESEARCH"):
            with self.subTest(disposition=disposition):
                doc = self.score([row("one", disposition, applied_receipt=self.live_receipt())], offline=False)
                self.assertEqual(doc["counts"]["open"], 1)
                self.assertRegex(doc["rows"][0]["reason"], "only .md files.*neither")
                doc = self.score([row("one", disposition, applied_receipt=self.live_receipt(guard=GUARD))],
                                 offline=False)
                self.assertEqual((doc["counts"]["landed"], doc["metrics"]["closed_with_guard"]), (1, 1))

    def test_live_code_pr_lands_and_a_cut_off_list_is_unknown(self):
        md = [dict(path=f"docs/{n}.md") for n in range(100)]
        cases = [(dict(files=[dict(path="a.md"), dict(path="a.py")], changedFiles=2), "other"),
                 (dict(files=md[:99] + [dict(path="a.py")], changedFiles=300), "other"),
                 (dict(files=md, changedFiles=101), "unknown"), (dict(files=md), "unknown"),
                 (dict(files=[], changedFiles=0), "unknown"), (dict(), "unknown")]
        for files, scope in cases:
            with self.subTest(scope=scope, files=len(files.get("files", []))):
                self.answer(**files)
                doc = self.score([row("one", applied_receipt=self.live_receipt())], offline=False)
                self.assertEqual(doc["counts"]["landed"], 1)
                self.assertEqual(doc["rows"][0]["applied_receipt"]["files_scope"], scope)
                self.assertEqual(doc["metrics"]["landed_with_unknown_files"], int(scope == "unknown"))
                self.assertIn("unknown: " + ("one" if scope == "unknown" else "none"), self.report)
        self.answer(files=md, changedFiles=100)
        doc = self.score([row("one", applied_receipt=self.live_receipt())], offline=False)
        self.assertEqual(doc["counts"]["open"], 1)

    def test_offline_says_it_cannot_see_pr_files(self):
        self.answer(files=[dict(path="SKILL.md")], changedFiles=1)
        doc = self.score([row("one", applied_receipt=self.live_receipt())])
        self.assertEqual(doc["counts"]["landed"], 1)
        self.assertIs(doc["metrics"]["pr_files_checked"], False)
        self.assertIsNone(doc["metrics"]["landed_with_unknown_files"])
        for text in (doc["files_note"], self.report, self.stdout):
            self.assertIn("PR files not checked", text)

    def test_live_merge_check_sets_receipt_only_after_sha_matches(self):
        applied = dict(receipt(), proof="https://github.com/example/project/commit/" + "a" * 40,
                       verified=False, check=dict(executed=False, result="skipped"))
        entries = [dict(id=n, applied_receipt=applied) for n in ("one", "two")]
        doc = self.score([row(n) for n in ("one", "two")], entries, offline=False)
        self.assertEqual(doc["counts"], dict(landed=2, rejected=0, open=0))
        self.assertEqual(doc["receipts_covering_multiple_findings"], 1)
        self.assertEqual((self.root / "calls").read_text(), "x")
        verified = doc["rows"][0]["applied_receipt"]
        self.assertIs(verified["verified"], True)
        self.assertEqual(verified["check"], dict(executed=True, result="passed"))
        for state, sha in (("CLOSED", "a" * 40), ("MERGED", "b" * 40)):
            with self.subTest(state=state, sha=sha):
                self.answer(state, sha)
                doc = self.score([row("one")], entries[:1], offline=False)
                self.assertEqual(doc["counts"]["open"], 1)
                self.assertIs(doc["rows"][0]["applied_receipt"]["verified"], False)
                self.assertTrue(doc["rows"][0]["reason"])

    def test_offline_trusts_recorded_receipt_fields_without_gh_or_file_lookup(self):
        doc = self.score([row("one", applied_receipt=receipt("installed-artifact"))])
        self.assertEqual(doc["counts"]["landed"], 1)
        self.assertFalse((self.root / "calls").exists())
        doc = self.score([row("one", applied_receipt=dict(receipt(), verified=False))])
        self.assertEqual(doc["counts"]["open"], 1)

    def test_live_installed_receipt_checks_proof_file(self):
        applied = receipt("installed-artifact", artifact="skill@v2")
        applied["proof"] = "installed.md"
        doc = self.score([row("one")], [dict(id="one", applied_receipt=applied)], offline=False)
        self.assertEqual(doc["counts"]["open"], 1)
        self.assertIn("proof", doc["rows"][0]["reason"])
        (self.root / "installed.md").write_text("Installed and checked\n")
        doc = self.score([row("one")], [dict(id="one", applied_receipt=applied)], offline=False)
        self.assertEqual(doc["counts"]["landed"], 1)

    def test_updates_fold_and_fable_final_disposition_wins(self):
        doc = self.score([row("one", "KEEP", track="old"), row("two", "PR-FIX")], late=[
            dict(id="one-r3", update=True, base_row_id="one", disposition="KEEP",
                 fable_final_disposition="SKILL-EDIT", track="new"),
            dict(id="two-r3", update=True, base_row_id="two", fable_final_disposition="KEEP")])
        self.assertEqual((doc["total"], doc["updates_folded"], doc["actionable"]), (2, 2, 1))
        self.assertEqual(doc["rows"][0]["id"], "one")
        self.assertEqual(doc["rows"][0]["final_disposition"], "SKILL-EDIT")
        self.assertEqual(doc["rows"][0]["owner"], "new")

    def test_partition_rejection_reason_and_owner(self):
        doc = self.score([row("one", track="skills"), row("two", "REJECTED", detail="Finding text"),
                          row("three", "PARKED", reason="Deferred"), row("four", "KEEP")],
                         [dict(id="one", owner="alice"), dict(id="two", rejected=dict(reason="Covered"))])
        self.assertEqual(doc["counts"], dict(landed=0, rejected=2, open=1))
        self.assertEqual(sum(doc["counts"].values()), doc["actionable"])
        self.assertEqual(doc["open_by_owner"]["alice"][0]["id"], "one")
        doc = self.score([row("one", "REJECTED", track="tools")])
        self.assertEqual(doc["rows"][0]["state"], "open")
        self.assertIn("reason", doc["rows"][0]["reason"])
        self.assertIn("tools", doc["open_by_owner"])

    def test_failed_installed_receipt_with_existing_log_stays_open(self):
        proof = self.root / "failed-install.log"
        proof.write_text("FAIL: installed version mismatch\n")
        applied = dict(receipt("installed-artifact", artifact="skill@v2"), proof=str(proof),
                       state="failed", verified=False, check=dict(executed=True, result="failed"))
        variants = [applied,
                    dict(receipt("installed-artifact"), proof=str(proof), verified=False),
                    dict(receipt("installed-artifact"), proof=str(proof), state="failed"),
                    dict(receipt("installed-artifact"), proof=str(proof), check=dict(executed=True, result="failed"))]
        for candidate in variants:
            with self.subTest(receipt=candidate):
                doc = self.score([row("one", applied_receipt=candidate)], offline=False)
                self.assertEqual(doc["counts"], dict(landed=0, rejected=0, open=1))
                self.assertIs(doc["rows"][0]["applied_receipt"]["verified"], False)

    def test_installed_proof_must_stay_inside_findings_directory(self):
        with tempfile.TemporaryDirectory(prefix="unrelated-proof-") as other:
            outside = Path(other) / "README.md"
            outside.write_text("Unrelated file\n")
            link = self.root / "escape.md"
            link.symlink_to(outside)
            relative = os.path.relpath(outside, self.root)
            for proof in (str(outside), relative, str(link)):
                with self.subTest(proof=proof):
                    applied = dict(receipt("installed-artifact"), proof=proof)
                    doc = self.score([row("one", applied_receipt=applied)], offline=False)
                    self.assertEqual(doc["counts"]["open"], 1)
                    self.assertIn("findings directory", doc["rows"][0]["reason"])

    def test_installed_relative_proof_is_beside_findings_not_landings(self):
        findings = self.root / "findings"
        findings.mkdir()
        (findings / "installed.md").write_text("Installed and checked\n")
        applied = dict(receipt("installed-artifact"), proof="installed.md")
        doc = self.score([row("one", applied_receipt=applied)], offline=False, findings_dir=findings)
        self.assertEqual(doc["counts"]["landed"], 1)

    def test_live_pr_requires_default_or_explicit_base(self):
        applied = dict(receipt(), proof="https://github.com/example/project/commit/" + "a" * 40)
        self.answer(base="parent-branch")
        doc = self.score([row("one", applied_receipt=applied)], offline=False)
        self.assertEqual(doc["counts"]["open"], 1)
        self.assertIn("base", doc["rows"][0]["reason"])
        applied["base"] = "parent-branch"
        doc = self.score([row("one", applied_receipt=applied)], offline=False)
        self.assertEqual(doc["counts"]["landed"], 1)

    def test_unknown_and_non_string_dispositions_are_open_violations(self):
        for disp in (["PR-FIX"], {"kind": "PR-FIX"}, 42, "MERGED", "KEPP"):
            with self.subTest(disposition=disp):
                doc = self.score([row("one", disp, applied_receipt=receipt())])
                self.assertEqual(doc["counts"]["open"], 1)
                self.assertEqual(len(doc["violations"]), 1)

    def test_detail_reason_and_string_rejection_match_supported_closure(self):
        doc = self.score([row("one", "DUPLICATE", detail="Covered by another row"), row("two")],
                         [dict(id="two", rejected="Covered by another PR")])
        self.assertEqual(doc["counts"]["rejected"], 2)

    def test_rescore_is_discoverable_in_help(self):
        result = subprocess.run([sys.executable, str(LEDGER), "--help"], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn("rescore --rows", result.stdout)

    def test_legacy_receipt_shapes_are_not_used(self):
        doc = self.score([row("one", landed=dict(pr_url="url", merge_sha="sha")),
                          row("two", installed=dict(artifact="tool", version_or_sha="v1", proof="x"))])
        self.assertEqual(doc["counts"]["open"], 2)

    def test_orphan_update_and_duplicate_ids_are_input_errors(self):
        for rows in ([dict(id="one-r3", update=True, base_row_id="one")], [row("one"), row("one")]):
            with self.subTest(rows=rows):
                self.score(rows, ok=False)
                self.assertFalse((self.root / "out").exists())


if __name__ == "__main__":
    unittest.main()
