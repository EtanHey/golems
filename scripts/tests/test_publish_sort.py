"""The baseline comparison must notice an unsuccessful sort."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class PublishSort(unittest.TestCase):
    def test_failed_sort(self):
        scripts = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            shim = Path(tmp) / "sort"
            shim.write_text('#!/bin/sh\ncase "$*" in *"/violations.txt") exit 2;; esac\nexec "$REAL_SORT" "$@"\n')
            shim.chmod(0o755)
            result = subprocess.run(["bash", "-ec", r'''
                suite_root=$HOME
                guard=$PWD/check-publish-boundary.sh
                policy=$PWD/publish-boundary-policy.yaml
                source tests/check-publish-boundary.test-parts/part-01.bash
                repo=$(new_repo sample)
                setup_retro "$repo"
                git -C "$repo" add -A
                declare_baseline "$repo" || { cat "$repo/printed-digests.txt"; exit 1; }
                git -C "$repo" add scripts/publish-boundary-known-violations.sha256
                run_guard_with_baseline "$repo" "$HOME/ok" || { cat "$HOME/ok"; exit 1; }
                setup_private_structure "$repo"
                git -C "$repo" add -A
                rc=0
                run_guard_with_baseline "$repo" "$HOME/growth" || rc=$?
                test "$rc" = 1 || { cat "$HOME/growth"; exit 1; }
                export REAL_SORT=$(command -v sort)
                export PATH="$HOME:$PATH"
                rc=0
                run_guard_with_baseline "$repo" "$HOME/failure" || rc=$?
                cat "$HOME/failure"
                test "$rc" = 2
            '''], cwd=scripts, env={"HOME": tmp, "PATH": os.environ["PATH"]},
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("configuration error", result.stdout)


if __name__ == "__main__":
    unittest.main()
