"""Check that the file replay distinguishes which assistant spoke last."""
import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "model_pin_suite", Path(__file__).resolve().parents[1] / "evals" / "run_suite.py"
)
run_suite = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_suite)


@pytest.mark.parametrize("fault", ["first", "advisory", "fixed", None])
def test_tail_replay_checks_evidence(monkeypatch, fault):
    run = run_suite.subprocess.run
    orders = []

    def replay(*args, **kwargs):
        path = Path(json.loads(kwargs["input"])["transcript_path"])
        first, last = [json.loads(line)["message"]["model"] for line in path.read_text().splitlines()]
        orders.append((first, last))
        proc = run(*args, **kwargs)
        reply = json.loads(proc.stdout)
        assert proc.returncode == 0 and f"seat model {last} " in reply["reason"]
        if fault == "first":
            reply["reason"] = reply["reason"].replace(last, first)
        elif fault == "advisory":
            reply["systemMessage"] = "transcript could not be read"
        elif fault == "fixed":
            reply["reason"] = reply["reason"].replace(last, orders[0][-1])
        proc.stdout = json.dumps(reply)
        return proc

    monkeypatch.setattr(run_suite, "TIMEOUT_SECONDS", 30)
    monkeypatch.setattr(run_suite.subprocess, "run", replay)
    ok, detail = run_suite.verify_transcript_path_tail()
    assert ok == (fault is None), detail
    if fault is None:
        assert orders == [orders[0], orders[0][::-1]]
