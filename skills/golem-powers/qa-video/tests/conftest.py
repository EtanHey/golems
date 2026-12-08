import pytest


@pytest.fixture(autouse=True)
def isolate_tokenlayer(monkeypatch, tmp_path):
    """Keep QA video tests independent of the host's TokenLayer installation."""
    monkeypatch.setenv("TOKENLAYER_BIN", str(tmp_path / "missing-tokenlayer"))
