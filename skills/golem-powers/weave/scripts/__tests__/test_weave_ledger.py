"""Fail-first receipt accounting through the real ledger CLI (no mocked ledger)."""
from __future__ import annotations

import copy
import json
import os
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


def row(name, disposition="SKILL-EDIT", **extra):
    return dict(id=name, title=name, disposition=disposition, **extra)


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
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 2 if strict else 0,
                             result.stdout + result.stderr)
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
        metrics = self.ledger([row("one", applied_receipt=first),
                               row("two", "PR-FIX", applied_receipt=second)])["metrics"]
        self.assertEqual(metrics["converged"], 2)
        self.assertEqual(metrics["receipts_covering_multiple_findings"], 1)

    def test_invalid_receipt_does_not_reserve_duplicate_identity(self):
        metrics = self.ledger([
            row("skipped", applied_receipt=dict(receipt(), check=dict(executed=False, result="passed"))),
            row("applied", applied_receipt=receipt())])["metrics"]
        self.assertEqual((metrics["converged"], metrics["open"]), (1, 1))
        self.assertEqual(metrics["receipts_covering_multiple_findings"], 0)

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

    def answer(self, state="MERGED", sha="a" * 40, base="master"):
        (self.root / "answer.json").write_text(json.dumps(dict(state=state, mergeCommit=dict(oid=sha), baseRefName=base)))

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
                                env=RedactedEnv({**os.environ, "PATH": str(self.bin)}))
        self.assertEqual([p.read_bytes() for p in paths], before)
        if not ok:
            self.assertNotEqual(result.returncode, 0)
            return result
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual({p.name for p in (self.root / "out").iterdir()}, {"convergence.json", "CONVERGENCE.md"})
        return json.loads((self.root / "out/convergence.json").read_text())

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
