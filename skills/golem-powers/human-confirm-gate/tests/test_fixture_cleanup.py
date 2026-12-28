"""Run the actual fixture and observe its home before any fallback cleanup."""
import os
import stat
import unittest
from unittest.mock import patch

import test_anchor
import test_gate


@unittest.skipUnless(callable(getattr(os, 'chflags', None)), 'requires immutable flags')
class FixtureCleanup(unittest.TestCase):
    def observe(self, case, interrupt=False, fail_setup=False):
        original = None

        setup = case.setUp

        def start():
            nonlocal original
            setup()
            original = case.home.lstat()
            self.assertTrue(case.policy.lstat().st_flags & stat.UF_IMMUTABLE)
            if fail_setup:
                case.fail('forced failure')

        case.setUp = start
        result = unittest.TestResult()
        try:
            if interrupt:
                with self.assertRaises(KeyboardInterrupt):
                    case.run(result)
            else:
                case.run(result)
                self.assertEqual(len(result.failures), 1, result.errors)
                self.assertIn('forced failure', result.failures[0][1])
            self.assertFalse(result.errors, result.errors)
            self.assertIsNotNone(original)
            self.assertFalse(case.home.exists(), f'fixture survived: {case.home.name}')
        finally:
            # A failing regression on the old fixture must not strand its lock.
            case.doCleanups()
            if original and case.home.exists() and os.path.samestat(original, case.home.lstat()):
                test_gate.Gate.unlock(case)
                case.scratch.cleanup()

    def test_failure_after_setup_lock(self):
        case = test_gate.Gate('test_human_consumed_once')
        self.observe(case, fail_setup=True)

    def test_failure_in_anchor_body(self):
        case = test_anchor.Anchor('test_anchor_rewrite_denies_human_and_lead_tokens')
        with patch.object(case, 'fresh_token', side_effect=AssertionError('forced failure')):
            self.observe(case)

    def test_interrupt_in_gate_body(self):
        case = test_gate.Gate('test_human_consumed_once')
        with patch.object(case, 'token', side_effect=KeyboardInterrupt):
            self.observe(case, interrupt=True)

    def test_replaced_home_is_left_alone(self):
        case = test_gate.Gate('test_human_consumed_once')
        self.addCleanup(case.doCleanups)
        case.setUp()
        try:
            with self.assertRaisesRegex(RuntimeError, 'fixture directory replaced'):
                test_gate.Gate.clean_home(case, case.home.parent.lstat())
            self.assertTrue(case.policy.lstat().st_flags & stat.UF_IMMUTABLE)
        finally:
            if not hasattr(test_gate.Gate, 'clean_home'):
                case.tearDown()
