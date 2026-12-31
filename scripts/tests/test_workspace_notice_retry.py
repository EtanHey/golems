"""Run the nightly notice CLI against one synthetic inbox and queue."""
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import time
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[2]
NOTICE = ROOT / "scripts/lib/worktree-gc-notice.py"


@pytest.fixture
def notices(monkeypatch):
    scratch = ROOT / "docs.local"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch, prefix="notice-retry-") as directory:
        home = Path(directory)
        repo, state, inbox = home / "sample", home / "state", home / "inbox"
        inbox.touch()
        settings = home / ".config/golems/worktree-gc-notify.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps(dict(inbox=str(inbox), default="@fixture", leads={})))

        def command(action, *args, census=""):
            try:
                with monkeypatch.context() as call:
                    call.setenv("HOME", str(home))
                    call.setenv("WORKTREE_GC_NOTICE_DIR", str(state))
                    call.setenv("WORKTREE_GC_NOTICE_NOW", "1700000000")
                    call.setenv("TZ", "UTC")
                    call.setattr(sys, "stdin", StringIO(census))
                    call.setattr(sys, "argv", [str(NOTICE), action, str(repo), *args])
                    runpy.run_path(str(NOTICE), run_name="__main__")
            finally:
                time.tzset()

        def queue(name):
            command("queue-removed", str(repo / name), name, "b" * 40, f"archived at fixture/{name}")

        command("begin")
        queue("first")
        yield SimpleNamespace(inbox=inbox, state=state, queue=queue, begin=lambda: command("begin"),
                              finish=lambda census="": command("finish", "", "", "", census=census))


@pytest.mark.parametrize("new_removal", [False, True])
def test_delivered_archive_survives_queue_unlink_error(notices, monkeypatch, new_removal):
    unlink = Path.unlink
    failed = []

    def fail_once(path, *args, **kwargs):
        if path.suffix == ".removed" and not failed:
            assert "archived at fixture/first" in notices.inbox.read_text()
            failed.append(path)
            raise OSError("fixture queue retirement failed")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_once)
    with pytest.raises(SystemExit, match="fixture queue retirement failed"):
        notices.finish()
    assert failed
    state, = notices.state.glob("*.json")
    assert json.loads(state.read_text())["entries"] == {}
    notices.begin()
    if new_removal:
        notices.queue("second")
    notices.finish()
    text = notices.inbox.read_text()
    assert text.count("archived at fixture/first") == 1, "delivered archive was posted twice"
    assert text.count("archived at fixture/second") == int(new_removal)
    assert text.count("### worktree-gc") == 1 + int(new_removal)
    assert "removed earlier" not in text and not failed[0].exists()


def test_undelivered_archive_retries_without_linked_worktrees(notices):
    notices.inbox.chmod(0o400)
    with pytest.raises(SystemExit, match="Permission denied|not a writable regular file"):
        notices.finish()
    assert not notices.inbox.read_text()
    notices.inbox.chmod(0o600)
    notices.begin()
    notices.finish()
    notices.begin()
    notices.finish()
    text = notices.inbox.read_text()
    assert "0 removed today, 1 removed earlier" in text
    assert text.count("archived at fixture/first") == 1


@pytest.mark.parametrize("replaced", [False, True])
def test_notice_written_to_a_carried_inbox_is_not_delivered(notices, monkeypatch, replaced):
    write = os.write

    def carried_first(fd, raw):
        if b"### worktree-gc" in raw:
            notices.inbox.rename(notices.inbox.with_name("carried"))
            if replaced:
                notices.inbox.touch()
        return write(fd, raw)

    with monkeypatch.context() as race:
        race.setattr(os, "write", carried_first)
        with pytest.raises(SystemExit, match="replaced during the write|No such file"):
            notices.finish()
    notices.inbox.touch()
    notices.begin()
    notices.finish()
    assert "archived at fixture/first" in notices.inbox.read_text()


def test_outbox_is_never_made_through_a_link(notices):
    settings = notices.inbox.parent / ".config/golems/worktree-gc-notify.json"
    settings.write_text(json.dumps(json.loads(settings.read_text()) | {"create": True}))
    elsewhere = notices.inbox.with_name("elsewhere")
    notices.inbox.unlink()
    notices.inbox.symlink_to(elsewhere)
    with pytest.raises(SystemExit, match="symbolic links"):
        notices.finish()
    assert not elsewhere.exists()
