"""The measurement must enforce its size limit while reading tracked files."""
import os
from pathlib import Path
import runpy
import subprocess
import sys


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/measure-repo-writes.py"


def test_read_stops_after_one_byte_past_the_limit(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    measure = runpy.run_path(str(SCRIPT))
    limit = measure["MAX_BYTES"]
    repo = tmp_path / "repo"
    env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"]}
    subprocess.run(["git", "init", "-q", str(repo)], env=env, check=True)
    large = repo / "large.txt"
    large.write_bytes(b"x" * 8192)
    (repo / "exact.txt").write_bytes(b" " * limit)
    (repo / "binary.dat").write_bytes(b"a\0b")
    subprocess.run(["git", "add", "."], cwd=repo, env=env, check=True)
    # Grow the tracked file sparsely, keeping its binary sniff window plain.
    with large.open("ab") as stream:
        stream.truncate(limit * 8)

    original = Path.open

    def guarded_open(path, *args, **kwargs):
        stream = original(path, *args, **kwargs)
        if path == large.resolve():
            read = stream.read

            def bounded_read(size=-1):
                assert 0 <= size <= limit + 1 - stream.tell()
                return read(size)

            stream.read = bounded_read
        return stream

    monkeypatch.setattr(Path, "open", guarded_open)
    assert measure["main"]([str(SCRIPT), str(repo)]) == 0
    assert capsys.readouterr().out.startswith("checked=1 refused=0 ")
