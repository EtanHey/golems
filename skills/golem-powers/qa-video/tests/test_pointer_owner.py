import importlib.util
import json
from pathlib import Path


def test_boundary_cue_belongs_to_its_subtitle(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts/narration-evidence.py"
    spec = importlib.util.spec_from_file_location("evidence", script)
    evidence = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(evidence)
    (tmp_path / "transcript.srt").write_text(
        "1\n00:00:00,000 --> 00:00:05,000\nOpening.\n\n"
        "2\n00:00:05,000 --> 00:00:10,000\nRight here.\n")
    (tmp_path / "narrated-items.json").write_text(json.dumps([
        dict(id="first", start_s=0, end_s=5), dict(id="second", start_s=5, end_s=10)]))
    assert evidence.first_pointer(tmp_path, "first") is None
    assert evidence.first_pointer(tmp_path, "second")[4] == "2"
