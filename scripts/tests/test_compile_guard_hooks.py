"""The CI cache is optional and must follow edits even in copied trees."""
import json
import os
from pathlib import Path
import subprocess
import sys


def test_compile_guard_hooks(tmp_path):
    script = Path(__file__).resolve().parents[1] / "ci/compile-guard-hooks.py"
    skills = tmp_path / "skills/golem-powers/sample"
    hooks = tmp_path / "scripts/hooks"
    shared = skills.parent / "_shared"
    single = skills.parent / "single/hooks"
    unrelated = skills.parent / "unrelated"
    for folder in (skills, hooks, shared, single, unrelated):
        folder.mkdir(parents=True)
        (folder / "example.py").write_text("answer = 1\n")

    def hook(source):
        return {"kind": "golems", "source": str(source.relative_to(tmp_path)),
                "command": "{python} -I -B {hooks}/golems-fail-open.py"}

    (hooks / "manifest.json").write_text(json.dumps({"hosts": {
        "first": [hook(skills), dict(hook(unrelated), kind="external")],
        "second": [hook(single / "example.py"), hook(skills),
                   dict(hook(unrelated), command="{node} other.mjs")],
    }}))
    (skills / "broken.py").write_text("if\n")
    env = {"PATH": os.environ["PATH"]}
    result = subprocess.run([sys.executable, "-I", str(script)], cwd=tmp_path, env=env,
                            capture_output=True, text=True, check=True)
    assert len(result.stdout.splitlines()) == 1
    assert not (unrelated / "__pycache__").exists()
    assert "4 files compiled, 1 skipped" in result.stdout
    for folder in (skills, hooks, shared, single):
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
