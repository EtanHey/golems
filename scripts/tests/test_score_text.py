import os
from pathlib import Path
import subprocess


def test_spike_scoring_keeps_unicode_and_drops_controls(tmp_path):
    script = """
    source ./score-providers.sh
    source ./score-workers.sh
    SPIKE_TIMES=10
    CHAT_SPIKE_TIMES=
    STALKER_GEM_SCORE_WINDOW_SECS=1
    log() { :; }
    build_score_prompt() { printf '%s' "$2"; }
    maybe_score_with_agy() {
        printf '%s' "$1" > "$result_dir/input"
        SCORE_RESULT='5|other|title|summary'
    }
    score_segment '## [00:10]' "$1" 10 5 "$2"
    """
    for text, expected in [("שלום עולם", "שלום עולם"), ("a\x01中文\x85é\x7f", "a中文é"), ("plain", "plain"),
                           ("first\tsecond\rthird", "first second third")]:
        subprocess.run(["bash", "-eu", "-c", script, "test", text, str(tmp_path)],
                       cwd=Path(__file__).resolve().parents[1] / "stalker/process",
                       env={"PATH": os.environ["PATH"], "PYTHONUTF8": "1"}, check=True)
        assert (tmp_path / "status").read_text().strip() == "scored"
        assert (tmp_path / "input").read_text() == expected
