"""Run with python3 scripts/tests/test_dispatch_staging.py from the checkout."""
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


HERE = Path(__file__).resolve().parent
SOURCE = HERE / "fixtures/codex-sessions"
SETUP = HERE / "test-repogolem-dispatch-parts/setup.bash"
STAGE = r"""
set -eo pipefail
source "$1"
CODEX_SESSION_FIXTURES=$2
dirname() { echo dirname >> calls; command dirname "$@"; }
mkdir() { echo mkdir >> calls; command mkdir "$@"; }
sed() { printf '%s\n' "${!#}" >> order; command sed "$@"; }
stage_codex_session_fixtures "home one" "$PWD/project" "$PWD/other"
stage_codex_session_fixtures "home two" "$PWD/second" "$PWD/another"
"""


class DispatchStaging(unittest.TestCase):
    def test_staging(self):
        scratch = HERE.parents[1] / "docs.local"
        scratch.mkdir(exist_ok=True)
        workspace = TemporaryDirectory(dir=scratch, prefix="dispatch-stage-")
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name)
        fixtures = root / "input"
        files = sorted(SOURCE.rglob("rollout-*.jsonl"))
        self.assertEqual(len(files), 3)
        stamps = {}
        for i, path in enumerate(files, 1):
            rel = path.relative_to(SOURCE)
            (fixtures / rel).parent.mkdir(parents=True, exist_ok=True)
            (fixtures / rel).write_bytes(path.read_bytes())
            stamps[rel] = (1786492800 + i * 3660) * 10**9
        child = dict(LC_ALL="C", TZ="UTC0", HOME=str(root), TMPDIR=str(root),
                     PATH=os.getenv("PATH", os.defpath))

        def stage(folder):
            folder.mkdir(exist_ok=True)
            return subprocess.run(
                ["/bin/bash", "--noprofile", "--norc", "-s", "--", SETUP, fixtures],
                input=STAGE, cwd=folder, env=child, text=True, capture_output=True,
                timeout=20,
            )

        def verify(folder, homes):
            seen = set()
            for home, match, other in homes:
                dest = folder / home / "sessions"
                self.assertEqual(sorted(p.relative_to(dest) for p in dest.rglob("*")
                                        if p.is_file()), sorted(stamps), "coverage")
                for rel, stamp in stamps.items():
                    output = dest / rel
                    info = output.stat()
                    self.assertNotIn(info.st_ino, seen, "shared output")
                    seen.add(info.st_ino)
                    self.assertEqual(info.st_nlink, 1)
                    data = (fixtures / rel).read_bytes()
                    data = data.replace(b"__MATCHING_CWD__", bytes(folder / match))
                    data = data.replace(b"__OTHER_CWD__", bytes(folder / other))
                    self.assertEqual(output.read_bytes(), data, "wrong root")
                    if stamp is not None:
                        self.assertEqual(info.st_mtime_ns, stamp)

        homes = [("home one", "project", "other"), ("home two", "second", "another")]
        counts = []
        for label in ("single", "multiple"):
            folder = root / label
            if label == "multiple":
                extra = Path("other day [1]/rollout-extra.jsonl")
                (fixtures / extra).parent.mkdir()
                (fixtures / extra).write_bytes(b"__OTHER_CWD__ __MATCHING_CWD__")
                (fixtures / "ignored.jsonl").touch()
                stamps[extra] = None
            self.assertEqual(stage(folder).returncode, 0)
            verify(folder, homes)
            with self.assertRaisesRegex(AssertionError, "shared output"):
                verify(folder, [homes[0], homes[0]])
            with self.assertRaisesRegex(AssertionError, "wrong root"):
                verify(folder, [("home one", "second", "another")])
            order = (folder / "order").read_text().splitlines()
            self.assertEqual(order, sorted(str(fixtures / p) for p in stamps) * 2)
            calls = (folder / "calls").read_text().splitlines()
            counts.append((calls.count("dirname"), calls.count("mkdir")))

        (root / "blocked").mkdir()
        (root / "blocked/home one").touch()
        self.assertNotEqual(stage(root / "blocked").returncode, 0)
        self.assertFalse((root / "blocked/order").exists())
        self.assertEqual(counts, [(0, 2), (0, 4)], "dirname, mkdir across two homes")


if __name__ == "__main__":
    unittest.main()
