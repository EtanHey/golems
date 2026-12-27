"""The CI cache is optional and must follow edits even in copied trees."""
import os
from pathlib import Path
import subprocess
import sys


def test_compile_guard_hooks(tmp_path):
    script = Path(__file__).resolve().parents[1] / "ci/compile-guard-hooks.py"
    skills = tmp_path / "skills/golem-powers/sample"
    hooks = tmp_path / "scripts/hooks"
    for folder in (skills, hooks):
        folder.mkdir(parents=True)
        (folder / "example.py").write_text("answer = 1\n")
    (skills / "broken.py").write_text("if\n")
    env = {"PATH": os.environ["PATH"]}
    result = subprocess.run([sys.executable, "-I", str(script)], cwd=tmp_path, env=env,
                            capture_output=True, text=True, check=True)
    assert len(result.stdout.splitlines()) == 1
    assert "2 files compiled, 1 skipped" in result.stdout
    for folder in (skills, hooks):
        source = folder / "example.py"
        cache, = (folder / "__pycache__").glob("example.*.pyc")
        assert cache.read_bytes()[4:8] == (3).to_bytes(4, "little")  # checked hash
        stamp = source.stat().st_mtime_ns
        source.write_text("answer = 2\n")
        os.utime(source, ns=(stamp, stamp))
        output = subprocess.check_output(
            [sys.executable, "-B", "-c", "import example; print(example.answer)"],
            cwd=folder, env=env, text=True)
        assert output.strip() == "2"
