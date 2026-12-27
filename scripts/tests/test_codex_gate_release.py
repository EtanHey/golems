"""Switch the release at the interpreter boundary, without a timing race."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


class GateRelease(unittest.TestCase):
    def test_release_switch_keeps_original_adapter_and_cwd(self):
        scratch = ROOT / "docs.local"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            home = Path(folder)
            hooks = home / "first release/scripts/hooks"
            hooks.mkdir(parents=True)
            shutil.copyfile(ROOT / "scripts/hooks/codex-gate.sh", hooks / "codex-gate.sh")
            (hooks / "adapter.py").write_text("import os, json; print(json.dumps({'cwd': os.getcwd()}))")
            (home / "current").symlink_to("first release")
            (home / "second").mkdir()
            (home / "next").symlink_to("second")
            python = home / "switch"
            python.write_text(
                '#!/bin/sh\n"$PYTHON" -I -B -c \'import os; os.replace("next", "current")\' || exit 1\n'
                'exec "$PYTHON" "$@"\n')
            python.chmod(0o700)
            shell = home / "current/scripts/hooks/codex-gate.sh"
            result = subprocess.run(
                ["/bin/sh", str(shell), "tmp-block", str(python), "adapter.py"],
                cwd=home, env={"HOME": str(home), "PATH": os.defpath, "PYTHON": sys.executable},
                capture_output=True, text=True, timeout=30)
            self.assertEqual((home / "current").resolve(), home / "second")
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            self.assertEqual(json.loads(result.stdout), {"cwd": str(home)})


if __name__ == "__main__":
    unittest.main()
