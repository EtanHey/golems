from pathlib import Path
import runpy
import unittest


score = runpy.run_path(str(Path(__file__).resolve().parents[2] / "skills/golem-powers/eas-prebuild-check/evals/run_eval_harness.py"))["score_assertion"]


class StepScore(unittest.TestCase):
    def test_status_belongs_to_step(self):
        for key, step, status in [
            ("check-01-fail", "[1/9] .easignore exists", "✗ FAIL"),
            ("check-01-warn", "[1/9] .easignore exists", "⚠ WARN"),
            ("check-01-pass-after-fix", "[1/9] .easignore exists", "✓ PASS"),
            ("check-03-warn", "[3/9] eas-cli version up to date", "⚠ WARN"),
            ("check-04-warn", "[4/9] Bundle ID consistency", "⚠ WARN"),
            ("check-05-fail", "[5/9] Version sync", "✗ FAIL"),
            ("check-06-fail", "[6/9] iOS devices registered", "✗ FAIL"),
            ("check-06-skipped", "[6/9] iOS devices registered", "⊘ SKIPPED\n      ad-hoc distribution not required"),
        ]:
            with self.subTest(key=key):
                self.assertEqual(score(key, f"{step}  {status}\n", 1, {}), 1)
                self.assertEqual(score(key, f"{step}  ℹ INFO\n[8/9] Other {status}\n", 1, {}), 0)

    def test_device_pass_with_unrelated_failure(self):
        output = "[5/9] Version sync ✗ FAIL\n[6/9] iOS devices registered ✓ PASS\n"
        self.assertEqual(score("no-device-failure", output, 1, {}), 1)


if __name__ == "__main__":
    unittest.main()
