from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

from test_workspace_lane import CLI, git, lane, tree


def test_new_close_retries_expired_keep(lane):
    opened = json.loads(lane.open("--detach").stdout)
    marker = Path(git(opened["path"], "rev-parse", "--absolute-git-dir")) / "golems-keep.json"
    for days in (1, -1):
        deadline = datetime.now(timezone.utc) + timedelta(days=days)
        marker.write_text(json.dumps(dict(who="fixture", why="testing",
                                          expires=deadline.strftime("%Y-%m-%dT%H:%M:%SZ"))))
        result = json.loads(lane.close(opened, ok=days < 0).stdout)
        if days > 0:
            assert result["disposition"] == "RETAINED" and "KEEP marker" in result["reason"]
    assert result["disposition"] == "REMOVED"
    receipt = Path(result["receipt"])
    before = receipt.read_bytes()
    assert json.loads(lane.close(opened).stdout) == result
    assert receipt.read_bytes() == before


def test_retired_write_failure_does_not_reopen(lane, monkeypatch):
    monkeypatch.syspath_prepend(str(CLI.parent))
    import lane as lifecycle

    opened = json.loads(lane.open("--detach").stdout)
    save = lifecycle.write_close_state
    failed = []

    def fail_once(destination, state):
        if state["stage"] == "retired" and not failed:
            failed.append(True)
            raise OSError("fixture write failure")
        save(destination, state)

    monkeypatch.setattr(lifecycle, "write_close_state", fail_once)
    result, code = lifecycle.close_lane(SimpleNamespace(lease_id=opened["lease_id"],
                                                        archive_root=str(lane.archive)))
    assert failed and code == 1 and result["disposition"] == "REMOVED"
    assert lane.record(opened)["state"] in ("closing", "closed")
    assert json.loads(lane.close(opened).stdout)["disposition"] == "REMOVED"
