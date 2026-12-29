"""Exercise close and its ledger without allocating or retiring a Git worktree."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import pytest

import lane


@pytest.fixture
def closing(monkeypatch):
    scratch = Path(__file__).resolve().parents[2] / "docs.local"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch, prefix="lane-replay-") as directory:
        root = Path(directory)
        monkeypatch.setenv("HOME", str(root))
        ledger = root / "ledger"
        ledger.mkdir()
        monkeypatch.setenv("GOLEMS_WORKSPACE_LEASES", str(ledger))
        repo = root / "repo"
        source = repo / ".worktrees/sample"
        note = source / "docs.local/note"
        note.parent.mkdir(parents=True)
        note.write_text("original note")
        target = ledger / "sample.json"
        branch = "refs/heads/sample"
        generation = {"root_identity": lane.generation.directory_identity(source), "branch": branch}
        lane.lease.persist(target, dict(
            schema=lane.lease.SCHEMA, lease_id="sample", state="bound", history=[], consumers=[],
            resource_kind="worktree", ownership="created", allocator="direct-git",
            host_environment="fixture", repo_common_dir=str(repo / ".git"), path=str(source),
            resource_generation=generation, head="a" * 40))
        args = SimpleNamespace(lease_id="sample", archive_root=str(root / "archive"))
        archive = root / "archive/sample"
        case = SimpleNamespace(source=source, archive=archive, receipts=[],
                               close=lambda: lane.close_lane(args), record=lambda: lane.lease.read_json(target))

        def retired(options):
            assert Path(options.path) == source and not case.receipts
            source.rename(root / "retired")
            return dict(schema=lane.lease.RECEIPT_SCHEMA, disposition="REMOVED", reason="fixture removed",
                        head=options.expect_head, path=str(source), repo_common_dir=str(repo / ".git"),
                        resource_generation=options.expect_generation, generation_check="verified",
                        receipt_out=options.receipt_out, archive_manifest=options.archive_manifest,
                        archive_manifest_sha256=lane.retire.regular_hash(archive / "manifest.json")[0],
                        quarantine_path=str(source.parent / ".retiring-test/sample"),
                        remove_rc=0, registered_after=False, physical_after=False,
                        quarantine_registered_after=False, quarantine_physical_after=False,
                        actual_registered_path=None), 0

        def run(command, **kwargs):
            if command[1] == lane.lease.__file__:
                return subprocess.run(command, **kwargs)
            assert command[1] == lane.retire.__file__
            # Exercise the child's real receipt writer, stdout and exit mapping.
            with monkeypatch.context() as child, redirect_stdout(StringIO()) as out:
                child.setattr(sys, "argv", command[1:])
                code = lane.retire.main()
            case.receipts.append(out.getvalue())
            return subprocess.CompletedProcess(command, code, stdout=out.getvalue(), stderr="")

        monkeypatch.setattr(lane, "subprocess", SimpleNamespace(run=run))
        monkeypatch.setattr(lane.generation, "capture",
                            lambda path: {"root_identity": lane.generation.directory_identity(path), "branch": branch})
        monkeypatch.setattr(lane.retire, "worktrees", lambda _: [{"worktree": str(repo)}])
        monkeypatch.setattr(lane.retire, "local_files", lambda _: ([("!!", "docs.local/")], "!! docs.local/\0"))
        monkeypatch.setattr(lane.retire, "retire", retired)
        yield case


def assert_replay(case, result, code):
    assert code == 1 and not case.source.exists()
    assert case.record()["state"] == "closing", "retirement must not reopen ownership"
    assert result["disposition"] != "RETAINED" and "recovery" in result["reason"]
    with pytest.raises(ValueError, match="lease is closing"):
        lane.lease_command("consumer", "add", "--lease-id", "sample", "--who", "late")
    original, = case.receipts
    note = case.archive / "files/docs.local/note"
    inode = note.stat().st_ino
    replay, code = case.close()
    assert code == 0 and replay["disposition"] == "REMOVED"
    assert case.record()["state"] == "closed"
    assert case.record()["terminal_receipt"] == json.loads(original)
    assert Path(replay["receipt"]).read_text() == original
    assert note.stat().st_ino == inode and note.read_text() == "original note"
    assert case.close() == (replay, 0) and len(case.receipts) == 1


@pytest.mark.parametrize("quarantine", [False, True])
def test_observation_error_after_retirement(closing, monkeypatch, quarantine):
    observe = lane.retire.observe
    failed = []

    def fail_once(observed, repo, path):
        if not failed and (path != closing.source) == quarantine:
            failed.append(path)
            return ["fixture observation failure"]
        return observe(observed, repo, path)

    monkeypatch.setattr(lane.retire, "observe", fail_once)
    result, code = closing.close()
    assert failed and "fixture observation failure" in result["reason"]
    assert_replay(closing, result, code)


@pytest.mark.parametrize("fault", ["write", "read"])
def test_receipt_io_after_retirement(closing, monkeypatch, fault):
    owner, name = ((lane.retire, "write_receipt") if fault == "write" else (lane.lease, "read_json"))
    original = getattr(owner, name)
    failed = []

    def fail_once(path, *args):
        if Path(path) == closing.archive / "receipt.json" and not failed:
            failed.append(path)
            raise OSError("fixture receipt failure")
        return original(path, *args)

    monkeypatch.setattr(owner, name, fail_once)
    result, code = closing.close()
    assert failed and json.loads(closing.receipts[0])["disposition"] == "REMOVED"
    if fault == "write":
        assert "receipt write failed" in closing.receipts[0]
    assert_replay(closing, result, code)


def test_receipt_replay_requires_fresh_absence_and_intact_archive(closing, monkeypatch):
    write = lane.retire.write_receipt

    def fail_receipt(path, payload):
        if Path(path).name == "receipt.json":
            raise OSError("fixture unavailable receipt file")
        write(path, payload)

    with monkeypatch.context() as failure:
        failure.setattr(lane.retire, "write_receipt", fail_receipt)
        result, code = closing.close()
        assert code == 1 and closing.record()["state"] == "closing", "preserve the original receipt"
        assert closing.close()[1] == 1 and closing.record()["state"] == "closing"
    closing.source.mkdir()
    assert "absence" in closing.close()[0]["reason"]
    assert closing.record()["state"] == "closing"
    closing.source.rmdir()
    note = closing.archive / "files/docs.local/note"
    note.write_text("damaged")
    assert "hash/size mismatch" in closing.close()[0]["reason"]
    assert closing.record()["state"] == "closing"
    note.write_text("original note")
    assert_replay(closing, result, code)


def test_keep_refusal_still_releases_close(closing, monkeypatch):
    def refuse(options):
        return dict(disposition="RETAINED", reason="KEEP marker: fixture", path=options.path), 2

    with monkeypatch.context() as hold:
        hold.setattr(lane.retire, "retire", refuse)
        result, code = closing.close()
    assert code == 1 and result["disposition"] == "RETAINED" and "KEEP" in result["reason"]
    assert closing.record()["state"] == "bound" and closing.source.is_dir()
    closing.receipts.clear()
    assert closing.close()[1] == 0 and len(closing.receipts) == 1


@pytest.mark.parametrize("stop", ["local_files", "retire"])
@pytest.mark.parametrize("status", ["?? new-note", " M tracked"], ids=["untracked", "dirty"])
def test_interrupted_refusal_returns_lease(closing, monkeypatch, stop, status):
    def interrupt(*args):
        raise SystemExit(77)

    # Stop after begin-close or after the archive is ready, before any removal.
    change = closing.source / status[3:]
    if status.startswith(" M"):
        change.write_text("original")
    with monkeypatch.context() as cut, pytest.raises(SystemExit, match="77"):
        cut.setattr(lane.retire, stop, interrupt)
        closing.close()
    assert closing.record()["state"] == "closing" and not closing.receipts
    change.write_text("unsaved")
    with monkeypatch.context() as dirty:
        dirty.setattr(lane.retire, "local_files", lambda _: ([], status + "\0"))
        for _ in range(2):
            result, code = closing.close()
            assert code == 1 and "uncommitted" in result["reason"]
            assert closing.record()["state"] == "bound", "ordinary refusal stranded a closing lease"
            assert result["disposition"] == "RETAINED" and not closing.receipts
            assert change.read_text() == "unsaved"
    change.rename(closing.source.parent / "saved")
    if status.startswith(" M"):
        change.write_text("original")
    result, code = closing.close()
    assert code == 0 and result["disposition"] == "REMOVED"
    assert closing.record()["state"] == "closed"
    assert closing.close() == (result, 0) and len(closing.receipts) == 1


@pytest.mark.parametrize("stop", ["local_files", "retire"])
def test_interrupted_branch_switch_returns_lease(closing, monkeypatch, stop):
    with monkeypatch.context() as cut, pytest.raises(KeyboardInterrupt):
        cut.setattr(lane.retire, stop, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
        closing.close()
    with monkeypatch.context() as changed:
        seen = dict(closing.record()["resource_generation"], branch="refs/heads/other")
        changed.setattr(lane.generation, "capture", lambda _: dict(seen, root_identity=[0, 0]))
        assert closing.close()[1] == 1
        assert closing.record()["state"] == "closing", "replaced folder returned its lease"
        changed.setattr(lane.generation, "capture", lambda _: seen)
        for _ in range(2):
            assert closing.close()[0]["generation_check"] == "mismatch"
            assert closing.record()["state"] == "bound", "branch switch stranded a closing lease"
    assert closing.close()[1] == 0 and closing.record()["state"] == "closed"
