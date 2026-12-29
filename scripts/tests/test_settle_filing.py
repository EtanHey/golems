"""Run the documented settle command with synthetic Git, trim and ownership checks."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[2]


def executable(path, text):
    path.write_text(text)
    path.chmod(0o700)


@pytest.fixture
def settle():
    doc = (ROOT / "docs/trim-builds.md").read_text()
    command = json.loads(doc.split("```json\n", 1)[1].split("```", 1)[0])["scripts"][0]["command"]
    scratch = ROOT / "docs.local"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch, prefix="settle-filing-") as directory:
        main = Path(directory)
        tree = main / "sample checkout"
        note = tree / "docs.local/note"
        note.parent.mkdir(parents=True)
        note.write_text("first")
        scripts = main / "scripts"
        (scripts / "lib").mkdir(parents=True)
        for name in ("settle-worktree", "lib/worktree-git-env.sh"):
            shutil.copy(ROOT / "scripts" / name, scripts / name)
        executable(scripts / "git", """#!/bin/sh
if [ "$1" = -C ]; then shift 2; fi
if [ "$1" = -c ]; then shift 2; fi
case "$*" in
  'rev-parse --local-env-vars') echo GIT_DIR ;;
  'rev-parse --path-format=absolute --git-common-dir') echo "$T3CODE_PROJECT_ROOT/.git" ;;
  'rev-parse HEAD') echo "$FIXTURE_HEAD" ;;
  'symbolic-ref --quiet --short HEAD') echo topic ;;
  'ls-files -z -o -i --exclude-standard --directory') printf 'docs.local/\\0' ;;
  diff*|ls-files*|check-ignore*|rev-list*) ;;
  *) exit 91 ;;
esac
""")
        executable(scripts / "trim-builds", """#!/bin/sh
if [ "$1" = --settle-check ]; then exit "$CHECK_RC"; fi
exit "$TRIM_RC"
""")
        # Only the file mode of the real archiver runs. Pin the date across both calls.
        executable(scripts / "worktree-close", f"""#!{sys.executable}
from datetime import date
import importlib.util, os, sys
assert sys.argv[1:] == ["--archive-only", os.environ["T3CODE_WORKTREE_PATH"]]
open("filing-attempted", "a").close()
if os.environ["FILE_RC"]:
    sys.exit(int(os.environ["FILE_RC"]))
spec = importlib.util.spec_from_file_location("archive", {str(ROOT / "scripts/lib/worktree-archive.py")!r})
archive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(archive)
class FixedDate(date):
    @classmethod
    def today(cls):
        return cls(2026, 1, 2)
archive.date = FixedDate
sys.exit(archive.main(["close", sys.argv[2], os.getcwd(), os.environ["FIXTURE_HEAD"],
                       "topic", "", "main", "file"]))
""")

        def run(*, trim=0, check=0, filing="", raw=False):
            args = ([str(scripts / "settle-worktree"), str(tree)] if raw else ["/bin/bash", "-c", command])
            return subprocess.run(args, cwd=main if raw else tree, capture_output=True, text=True,
                                  env=dict(HOME=str(main), PATH=f"{scripts}:/bin:/usr/bin",
                                           T3CODE_PROJECT_ROOT=str(main), T3CODE_WORKTREE_PATH=str(tree),
                                           PYTHONDONTWRITEBYTECODE="1", FIXTURE_HEAD="a" * 40,
                                           TRIM_RC=str(trim), CHECK_RC=str(check), FILE_RC=str(filing)))

        yield SimpleNamespace(run=run, main=main, note=note, attempted=main / "filing-attempted")


def test_changed_note_on_same_day_keeps_settle_terminal(settle):
    first = settle.run()
    assert first.returncode == 0 and "worktree-close: filed" in first.stdout, first.stderr
    filed, = settle.main.glob("docs.local/worktrees-closed/*/files/docs.local/note")
    assert filed.read_text() == "first"
    settle.note.write_text("second")
    again = settle.run()
    assert "archive destination exists" in again.stdout and "filing held" in again.stderr
    assert filed.read_text() == "first" and settle.note.read_text() == "second"
    assert again.returncode != 0, "settle must report the filing collision"
    assert ("terminal open to protect unfiled notes" in again.stderr
            and "retry on a later day" in again.stderr
            and "save the newer notes by hand" in again.stderr), "explain how to resolve a same-day hold"


@pytest.mark.parametrize("failure", [1, 2])
def test_filing_error_wins_over_trim_failure(settle, failure):
    assert settle.run(raw=True, trim=1, filing=failure).returncode == failure
    result = settle.run(trim=1, filing=failure)
    assert "filing held" in result.stderr
    assert result.returncode != 0, "filing failure must reach settlement"


@pytest.mark.parametrize("check, trim", [(4, 0), (0, 4)])
def test_keep_stops_settle_before_filing(settle, check, trim):
    assert settle.run(check=check, trim=trim).returncode != 0
    assert not settle.attempted.exists()


@pytest.mark.parametrize("filing", [0, 3])
def test_settle_tolerates_trim_failure_after_filing_or_unmerged(settle, filing):
    assert settle.run(trim=1, filing=filing).returncode == 0 and settle.attempted.exists()
    assert settle.run(raw=True, trim=1, filing=filing).returncode == 1
