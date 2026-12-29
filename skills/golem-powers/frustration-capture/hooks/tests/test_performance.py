import json
import subprocess
import sys
import time
from pathlib import Path


HOOK = Path(__file__).resolve().parents[1] / "frustration-capture-prompt.py"


PROMPTS = [
    "No, that's wrong",
    "What the fuck, I told you no",
    "Check the build status",
    "Why not just use the existing hook?",
    "STOP doing that",
    "No no no no no, read the file",
    "What do you mean by green?",
    "I can do it myself",
    "Please review the PR",
    "Are you serious, we spoke about this",
]


def run_prompt(prompt, home, timeout):
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps({"user_prompt": prompt}),
        env={"HOME": str(home)},
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def assert_detected(result):
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == "UserPromptSubmit"
    assert "FRUSTRATION SIGNAL DETECTED" in output["additionalContext"]


def test_all_prompts_under_500ms(tmp_path):
    timings = []
    for prompt in PROMPTS:
        start = time.perf_counter()
        result = run_prompt(prompt, tmp_path, timeout=1)
        elapsed_ms = (time.perf_counter() - start) * 1000
        timings.append(elapsed_ms)
        assert result.returncode == 0
        if prompt == PROMPTS[1]:
            assert_detected(result)

    assert max(timings) < 500, timings


def test_pathological_no_context_prompt_is_linear(tmp_path):
    # CodeQL py/redos #2: "no commit" + many '-' with no "yet" made the
    # negative-context regex backtrack exponentially.
    assert_detected(run_prompt(PROMPTS[1], tmp_path, timeout=5))
    start = time.perf_counter()
    result = run_prompt("no commit" + "-" * 40 + "!", tmp_path, timeout=5)
    elapsed_ms = (time.perf_counter() - start) * 1000
    assert result.returncode == 0
    assert elapsed_ms < 1000, elapsed_ms
