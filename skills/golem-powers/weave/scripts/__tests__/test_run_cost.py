"""Exercise the offline CLI using invented accounting only."""
import json
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLI = HERE.parent / "run-cost.py"
FIXTURE = HERE / "fixtures" / "run-cost.json"


class RunCost(unittest.TestCase):
    def setUp(self):
        self.run_data = json.loads(FIXTURE.read_text())

    def invoke(self, expected=0, raw=None, bound=None):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            path.write_text(raw if raw is not None else json.dumps(self.run_data))
            args = [] if bound is None else ["--extra-usd", bound]
            proc = subprocess.run([sys.executable, "-B", str(CLI), str(path), *args],
                                  text=True, capture_output=True, env={})
        self.assertNotIn("invented-private-field", proc.stdout + proc.stderr)
        self.assertEqual(proc.returncode, expected)
        if expected == 2:
            self.assertEqual(proc.stdout, "")
            self.assertEqual(proc.stderr, "Invalid accounting input\n")
            return
        self.assertEqual(proc.stderr, "")
        return json.loads(proc.stdout)

    def test_tokens_per_true(self):
        result = self.invoke()
        self.assertEqual(result["per_distinct"]["observed_tokens"], 100)
        self.assertEqual(result["per_distinct"]["recorded_usd"], "0.0005")
        self.assertEqual(result["reader"]["itemized_retries"], 1)
        self.assertEqual((result["held"], result["distinct"]), (3, 2))
        self.assertEqual(result["per_held"]["observed_tokens"], 200 / 3)
        self.run_data["checkers"][0]["micro_usd"] = 500
        self.assertEqual(self.invoke()["per_distinct"]["recorded_usd"], "0.0006")
        self.run_data["checkers"] = []
        self.invoke(2)

    def test_tiny_costs_are_fixed_point(self):
        reader = self.run_data["readers"][0]
        reader["retries"] = []
        reader["micro_usd"] = self.run_data["checkers"][0]["micro_usd"] = 1
        self.run_data["held_spans"] = [[[1, 1], [2, 2], [3, 3]]]
        recorded = Decimal("0.000002")
        allowance = Decimal("0.0000001")

        def assert_money(value, expected):
            self.assertRegex(value, r"^[0-9]+\.[0-9]+$")
            self.assertEqual(Decimal(value), expected)

        complete = self.invoke()
        self.assertEqual(complete["status"], "ok")
        self.assertIsNone(complete["allowance_usd"])
        self.run_data["missing_attempts"] = True
        bounded = self.invoke(bound="0.0000001")
        self.assertEqual(bounded["status"], "bounded_incomplete")
        assert_money(complete["recorded_usd"], recorded)
        for rate in ("per_distinct", "per_held"):
            with self.subTest(rate=rate):
                self.assertIsNone(complete[rate]["conditional_upper_usd"])
                assert_money(complete[rate]["recorded_usd"], recorded / 3)
                assert_money(bounded[rate]["recorded_usd"], recorded / 3)
                assert_money(bounded[rate]["conditional_upper_usd"], (recorded + allowance) / 3)
        assert_money(bounded["allowance_usd"], allowance)

    def test_order_and_original_chunks(self):
        # A repeated look on the first chunk cannot erase a hit on the second.
        self.run_data["chunks"] = 2
        self.run_data["readers"][0]["finds"] = 2
        self.run_data["readers"].append(dict(self.run_data["readers"][0], unit=1, finds=1))
        self.run_data["held_spans"] = [[[1, 3], [1, 3]], [[1, 3]]]
        self.assertEqual(self.invoke()["distinct"], 2)
        self.run_data["readers"][0]["finds"] = 3
        self.run_data["readers"][1]["finds"] = 0
        self.run_data["held_spans"] = [[[3, 6], [1, 3], [5, 7]], []]
        self.assertEqual(self.invoke()["distinct"], 1)
        self.run_data["held_spans"] = [[[2, 1]], []]
        self.invoke(2)

    def test_bound_only_covers_missing_attempts(self):
        self.run_data["missing_attempts"] = True
        unbounded = self.invoke(1)
        self.assertEqual(unbounded["status"], "incomplete_attempts")
        self.assertIsNone(unbounded["per_distinct"])
        result = self.invoke(bound="0.001")
        self.assertEqual(result["status"], "bounded_incomplete")
        self.assertTrue(result["missing_attempts"])
        self.assertEqual(result["allowance_usd"], "0.001")
        self.assertEqual(result["per_distinct"]["conditional_upper_usd"], "0.001")
        self.assertEqual(result["per_distinct"]["observed_tokens"], 100)
        self.assertEqual(self.invoke(bound="0")["status"], "bounded_incomplete")
        for bound in ("-1", "NaN", "Infinity", "-Infinity", "invalid"):
            self.invoke(2, bound=bound)
        self.run_data["checkers"].append(self.run_data["checkers"][0])
        self.invoke(2, bound="1")
        self.run_data["checkers"].pop()
        del self.run_data["checkers"][0]["micro_usd"]
        self.invoke(2, bound="1")

    def test_upper_rates_cover_exact_total(self):
        self.run_data["missing_attempts"] = True
        for amount in ("1e-100", "0", "1e99"):
            result = self.invoke(bound=amount)
            total = Fraction("0.001") + Fraction(amount)
            for key, count in (("per_distinct", 2), ("per_held", 3)):
                with self.subTest(amount=amount, key=key):
                    value = result[key]["conditional_upper_usd"]
                    rate = Fraction(value)
                    self.assertGreaterEqual(rate * count, total)
                    self.assertLess(rate - total / count, Fraction(10) ** Decimal(value).as_tuple().exponent)

    def test_allowance_precision_limit(self):
        self.run_data["missing_attempts"] = True
        for amount in ("1e-1000000", "0e-1000000", "1e-101", "1e100"):
            with self.subTest(amount=amount):
                self.invoke(2, bound=amount)
        for amount in ("1e-100", "1e99"):
            result = self.invoke(bound=amount)
            self.assertEqual(result["allowance_usd"], format(Decimal(amount), "f"))

    def test_partial(self):
        self.run_data["missing_attempts"] = True
        for key, value in (("checked", 2), ("complete", False), ("held_spans", [[]])):
            with self.subTest(key=key):
                old = self.run_data[key]
                self.run_data[key] = value
                result = self.invoke(1, bound="1")
                self.assertIsNone(result["per_distinct"])
                self.assertIsNone(result["per_held"])
                status = "zero_true" if key == "held_spans" else "incomplete"
                self.assertEqual(result["status"], status)
                self.run_data[key] = old

    def test_duplicate(self):
        for key in ("readers", "checkers"):
            rows = self.run_data[key]
            rows.append(rows[0])
            self.invoke(2)
            rows.pop()
        self.invoke(2, '{"checked":1,"checked":2}')

    def test_missing_or_invalid(self):
        for item in (self.run_data["readers"][0]["retries"][0],
                     self.run_data["checkers"][0]):
            for key in ("micro_usd", "input_tokens", "output_tokens"):
                old = item.pop(key)
                self.invoke(2)
                item[key] = False
                self.invoke(2)
                item[key] = old

    def test_private_data(self):
        self.run_data["checkers"][0]["detail"] = "invented-private-field"
        self.invoke(2)
        self.invoke(2, "invented-private-field")


if __name__ == "__main__":
    unittest.main()
