"""A failing weave CLI helper must not print process-environment values."""

import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

TOKEN = "synthetic-not-a-secret-1234"
OTHER = "synthetic-secret-value-5678"
HERE = Path(__file__).resolve().parent
PYTEST_PATH = str(Path(pytest.__file__).resolve().parents[1])


def test_failed_cli_omits_process_environment(tmp_path):
    probe = tmp_path / "test_probe_env_fail.py"
    probe.write_text(textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(HERE)!r})
        import os
        from test_p0b_tools import Tools

        class Probe(Tools):
            def test_forced_failure(self):
                self.cli("missing-on-purpose.py", rc=0, env={{
                    key: os.environ[key] for key in
                    ("PATH", "HOME", "GOLEMS_FAKE_TOKEN", "SYNTHETIC_API_SECRET")
                }})
    """))
    child = {
        "GOLEMS_FAKE_TOKEN": TOKEN,
        "SYNTHETIC_API_SECRET": OTHER,
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "PYTHONPATH": PYTEST_PATH,
        "PYTHONNOUSERSITE": "1",
    }
    node = f"{probe.name}::Probe::test_forced_failure"
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", node, "-q", "-rf", "--tb=long",
         "--noconftest", f"--rootdir={tmp_path}", "-p", "no:cacheprovider"],
        capture_output=True, text=True, env=child, cwd=tmp_path,
    )
    out = proc.stdout + proc.stderr
    reported = (
        proc.returncode == 1 and "AssertionError" in out
        and f"FAILED {node}" in out
    )
    leaked = TOKEN in out or OTHER in out
    proof = os.environ.get("ENV_REDACT_PROOF")
    if proof:
        markers = [name for name in (
            "AssertionError", "ImportError", "ModuleNotFoundError", "ERROR",
            "failed", "passed",
        ) if name in out]
        Path(proof).write_text(
            f"leaked={'yes' if leaked else 'no'}\n"
            f"reported={'yes' if reported else 'no'}\n"
            f"child_rc={proc.returncode}\n"
            f"markers={','.join(markers)}\n"
        )
    assert reported, "the forced failure was not reported"
    assert not leaked
