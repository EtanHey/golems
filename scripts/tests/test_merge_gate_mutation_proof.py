"""Only pytest test failures count as caught mutations."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch


class MutationProof(unittest.TestCase):
    def proof(self, code):
        main = runpy.run_path(str(Path(__file__).with_name('merge_gate_mutation_proof.py')))['main']
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'hook.py').write_text('original')
            main.__globals__.update(REPO=root, HOOK_REL='hook.py', export=lambda _: root,
                                    MUTANTS=[('example', 'original', 'changed')])
            results = [subprocess.CompletedProcess([], 0, '', ''),
                       subprocess.CompletedProcess([], code, 'test output', 'test error')]
            out, err = StringIO(), StringIO()
            with patch.object(subprocess, 'run', side_effect=results), redirect_stdout(out), redirect_stderr(err):
                status = main()
            return status, out.getvalue(), err.getvalue()

    def test_interrupted_or_invalid_run_is_incomplete(self):
        for code in (-9, 2, 3, 4, 5):
            with self.subTest(code=code):
                status, out, err = self.proof(code)
                self.assertNotEqual(status, 0)
                self.assertIn(f'INCOMPLETE  example: pytest exit {code}', out)
                self.assertIn('0/1 mutants caught', out)
                self.assertNotIn('CAUGHT', out)
                self.assertIn('test output', err)
                self.assertIn('test error', err)

    def test_only_a_failed_test_catches_a_mutation(self):
        status, out, _ = self.proof(1)
        self.assertEqual(status, 0)
        self.assertIn('CAUGHT', out)
        status, out, _ = self.proof(0)
        self.assertNotEqual(status, 0)
        self.assertIn('SURVIVED', out)
