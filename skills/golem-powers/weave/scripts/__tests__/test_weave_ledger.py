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


if __name__ == "__main__":
    unittest.main()
