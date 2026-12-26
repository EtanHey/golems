"""Stage A speaker/context gate tests (SHIP-1 v2).

The 3 POSITIVE-suppression fixtures are the real false-fires observed in a single
skillCreator session — agent-relay + harness text the regex layer wrongly matched
on "no"/"stop"/"NOT". The NEGATIVE fixtures are paraphrased operator corrections (synthetic
equivalents preserving the trigger shapes) that MUST still pass through to the
regex layer (recall-preserving).
"""

import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent.parent / "frustration-capture-prompt.py"

spec = importlib.util.spec_from_file_location("fchook", HOOK)
fchook = importlib.util.module_from_spec(spec)
sys.modules["fchook"] = fchook  # register so @dataclass can resolve __module__
spec.loader.exec_module(fchook)


# --- Stage A unit: suppress agent-relay / harness, never genuine Etan ----------

SUPPRESS_FIXTURES = [
    # 1. Autonomous-loop instruction text (harness) — matched "no"/"stop".
    "# Autonomous loop tick (dynamic pacing)\nRun the autonomous check. "
    "If everything is quiet, say so and stop. Do NOT invent new work.",
    # 2. orc agent relay green-light — matched "No"/"NOT".
    "[orc gen-9 → skillCreator] GREEN-LIGHT Stage A NOW. NOT Haiku, "
    "NOT exclusion-list-only. Don't wait on B.",
    # 3. Another relay form (no space around arrow) — matched "no".
    "[skillCreator→voicelayer-LEAD] No need to escalate; the border-glow "
    "residual does not block SHIP.",
    # harness markers
    "<system-reminder>As you answer, you can use the following context...</system-reminder>",
    "[FRUSTRATION SIGNAL DETECTED - Tier 1] User correction pattern matched: 'no'.",
    "IMPORTANT: After completing your current task, you MUST address the message. "
    "Do not ignore it.",
    # orchestrator-monitor cron prompts (recurring false-fire class) — contain
    # "no"/"stop" but are scheduled agent prompts, never Etan corrections.
    "SILENT orchestrator-monitor tick. Stay silent unless a REAL event occurred; "
    "do not narrate, do not stop the loop.",
    "# Autonomous loop tick (dynamic pacing)\nRun the autonomous check using the "
    "loop instructions established earlier.",
    # orc fleet-monitor cron opener — the real false-fire #428 missed (its opener
    # carried none of the covered markers, so "no"/"stop" in the body fired).
    "FLEET MONITOR TICK (orc gen-9). Codex s:63 working, no PR yet; do not narrate, "
    "do not stop the loop unless a real event occurred.",
    # gen-12 live phrasing (dropped "MONITOR") — #479 marker miss; RE-SCORE §2.
    "FLEET TICK (gen-12 orc, R5/R6.5/R8). Codex s:63 working, no PR yet; do not narrate, "
    "do not stop the loop unless a real event occurred.",
    # Workflow/task notifications quote prior Etan corrections and profanity; the
    # quoted trigger text is not a live correction in the current turn.
    "<task-notification>\n"
    "<summary>Agent completed</summary>\n"
    "<result>Historical operator quote: \"why the hell is this not merged yet?\"</result>\n"
    "</task-notification>",
    # Queued command attachments and dispatch briefs relay standing rules. They
    # are not live corrections even when they contain NO/NOT/--print/-p language.
    '{"attachment":{"type":"queued_command","prompt":"STANDING-RULES block: '
    'NO --print/-p mode EVER; do NOT use source ~/.zshrc."}}',
    "Dispatch brief quoting standing rules:\n"
    "- NO --print/-p mode EVER\n"
    "- no source ~/.zshrc\n"
    "This is context for a worker, not a live correction.",
]

# Genuine Etan corrections — Stage A must NOT suppress (regex layer must still run).
PASSTHROUGH_FIXTURES = [
    "no, I use Firefox as my main, not Chrome.",
    "Stop orchestrating. Be the leader, not a dispatcher.",
    "wait, are we not running the checks first?",
    "that's wrong — the marker is not on the line.",
    "why not just rename it?",
    "Worker brief? No, this is live — I told you, no --print/-p ever.",
]


def test_suppresses_known_false_fires():
    for text in SUPPRESS_FIXTURES:
        suppress, reason = fchook.speaker_suppresses(text)
        assert suppress is True, f"should suppress but did not: {text!r}"
        assert reason, "suppression must carry a reason"


def test_passes_through_genuine_corrections():
    for text in PASSTHROUGH_FIXTURES:
        suppress, _ = fchook.speaker_suppresses(text)
        assert suppress is False, f"wrongly suppressed a genuine correction: {text!r}"


def test_env_disable_bypasses_gate(monkeypatch):
    monkeypatch.setenv("FRUSTRATION_STAGE_A_DISABLED", "1")
    suppress, _ = fchook.speaker_suppresses("[orc gen-9 → skillCreator] no.")
    assert suppress is False


def test_empty_prompt_not_suppressed():
    assert fchook.speaker_suppresses("") == (False, "")


# --- End-to-end: hook emits nothing for false-fires, fires for real ones ------

def _run_hook(prompt: str) -> str:
    proc = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps({"user_prompt": prompt}),
        capture_output=True,
        text=True,
        timeout=10,
    )
    return proc.stdout.strip()


def test_e2e_false_fire_emits_nothing():
    # Relay containing "no" would have fired the regex; Stage A must silence it.
    out = _run_hook("[orc gen-9 → skillCreator] No, NOT Haiku. Proceed.")
    assert out in ("", "{}"), f"expected no activation, got: {out!r}"


def test_e2e_negative_context_no_phrases_do_not_fire():
    prompts = [
        "MISSION COMPLETE (no action).",
        "Branch cleanup result: no-op; preserve the current state.",
        'Historical quote from yesterday: "No, I use Firefox as my main, not Chrome."',
    ]
    for prompt in prompts:
        out = _run_hook(prompt)
        assert out in ("", "{}"), f"expected negative context to stay silent: {prompt!r} -> {out!r}"


def test_e2e_genuine_correction_still_fires():
    out = _run_hook("no, that's wrong — I told you to use Firefox.")
    assert "FRUSTRATION SIGNAL DETECTED" in out, f"genuine correction did not fire: {out!r}"


def test_e2e_genuine_corrections_survive_negative_context_words():
    prompts = [
        "No, this is not a no-op; you should have dispatched the worker.",
        "Why are you using --print/-p? I told you no --print ever.",
        'Historical snippets: "old quote" no, that is wrong "another old quote".',
    ]
    for prompt in prompts:
        out = _run_hook(prompt)
        assert "FRUSTRATION SIGNAL DETECTED" in out, f"genuine correction did not fire: {prompt!r} -> {out!r}"


T3_HEADER = (
    "[T3 Code: this message came through T3 Code's tools, "
    "not from the user typing in this chat.]"
)


CHILD_REPORT = 'Delegated task "Check parser.v2 [sample]" [completed] (…a2f4):'


@pytest.mark.parametrize("suffix", ["26-1", "X", "task_1234567"])
def test_titled_report_accepts_short_text_ids(suffix, tmp_path):
    prompt = CHILD_REPORT.replace("a2f4", suffix) + "\nResult: wrong field."
    _assert_hook_output(prompt, False, tmp_path)


@pytest.mark.parametrize("suffix", ["", "x" * 13, "a b", "a[b", "a]b", "a(b", "a)b", "a\nb"])
def test_malformed_report_id_keeps_complaint_live(suffix, tmp_path):
    prompt = CHILD_REPORT.replace("a2f4", suffix) + "\nResult: wrong field."
    _assert_hook_output(prompt, True, tmp_path)


TECHNICAL_AND_T3_CASES = [
    (CHILD_REPORT + "\nDONE. No push, nothing else changed.", True, False),
    (CHILD_REPORT + "\nResult: stop at the wrong field.", True, False),
    ('Delegated task "parse-input" [failed] (…1234):\nResult: wrong field.', True, False),
    ("no, that is wrong, I told you twice", False, True),
    ("This is wrong: " + CHILD_REPORT + "\nResult pending.", False, True),
    ('Delegated task "parse-input" is wrong.', False, True),
    (CHILD_REPORT + " That is wrong.", False, True),
    (CHILD_REPORT + "\n\nno, you did it again", False, True),
    ('Delegated task "two" "titles" [completed] (…1234):\nWrong field.', False, True),
    ('Delegated task "two\nlines" [completed] (…1234):\nWrong field.', False, True),
    ('Delegated task "parse" [completed] (1234):\nWrong field.', False, True),
    ("The Stop hook returns JSON.", False, False),
    ("The Stop key is configured.", False, False),
    ("Fixture label: wrong token.", False, False),
    (T3_HEADER + "\nWorker report: wrong token fixture passes.", True, False),
    ("Delegated task node:synthetic-123 (Parser: label check) [completed]:\nResult: stop after the wrong token fixture.", True, False),
    ("<task-notification>Wrong token; stop.</task-notification>", True, False),
    ("Stop changing the production database.", False, True),
    ("Wrong, the answer should be 42.", False, True),
    ("Your test uses the wrong token; change it.", False, True),
    ("Worker report: wrong token fixture passes.", False, True),
    ("The Stop hook is wrong; fix it.", False, True),
    ("Fixture label: wrong token. Stop changing the database.", False, True),
    ("No, the delegated task node:synthetic-123 (Parser check) [completed] result is wrong.", False, True),
    ("Delegated task node:synthetic-123 is wrong; stop it.", False, True),
    ("Delegated task node:synthetic-123 (Parser check) [completed] is wrong; stop it.", False, True),
    ("Your T3 header is wrong: " + T3_HEADER, False, True),
    ("Stop changing the Stop hook.", False, True),
]


@pytest.mark.parametrize(("prompt", "suppressed", "fires"), TECHNICAL_AND_T3_CASES)
def test_technical_text_and_t3_notifications(prompt, suppressed, fires):
    """Exercise the real speaker gate followed by the matcher."""
    assert fchook.speaker_suppresses(prompt)[0] is suppressed
    matches = [] if suppressed else fchook.detect(prompt, time.monotonic())
    assert bool(matches) is fires


@pytest.mark.parametrize(("prompt", "suppressed", "fires"), TECHNICAL_AND_T3_CASES)
def test_technical_text_and_t3_stdin_stdout(prompt, suppressed, fires, tmp_path):
    _assert_hook_output(prompt, fires, tmp_path)


def _assert_hook_output(prompt, fires, tmp_path):
    """Run the real hook with writes confined to an isolated fixture root."""
    env = dict(HOME=str(tmp_path),
               FRUSTRATION_HOOK_LOG=str(tmp_path / "hook.err.log"))
    result = subprocess.run(
        [sys.executable, str(HOOK)], input=json.dumps({"user_prompt": prompt}),
        text=True, capture_output=True, timeout=2, env=env,
    )
    assert result.returncode == 0
    assert result.stderr == ""
    if fires:
        assert "FRUSTRATION SIGNAL DETECTED" in result.stdout
    else:
        assert result.stdout.strip() in ("", "{}")


# Transport syntax is real-shaped; identifiers, titles and payloads are synthetic.
T3_AGENT_HEADER = (
    '[T3 Code: the agent in T3 thread "Synthetic parser lane" '
    '(synthetic-thread-9) sent this message, not the user.]'
)
T3_NOTICE_OPENERS = [
    pytest.param(T3_HEADER, id="tools-header"),
    pytest.param(T3_AGENT_HEADER, id="agent-header"),
    *[
        pytest.param(
            "Delegated task node:delegated-task:synthetic%3Aparser "
            f"(Parser: synthetic label) [{status}]:",
            id=status,
        )
        for status in ("completed", "failed", "cancelled", "interrupted")
    ],
    pytest.param(
        "Delegated task node:synthetic-question asked a question and is still working. "
        "Read it with t3_pending_request_read and answer the request.",
        id="question",
    ),
    pytest.param(
        "Delegated task node:synthetic-remote (Synthetic remote check) [completed]. "
        "Use task_status with taskId synthetic-remote to read the result.",
        id="remote-inline",
    ),
    pytest.param(
        "Update on pull request #42 (Synthetic parser change), "
        "which T3 Code is watching for you:",
        id="pr-watch",
    ),
    pytest.param(
        'The thread you launched, [Synthetic parser lane](t3-thread://synthetic-9), ended: failed',
        id="thread-ended",
    ),
    pytest.param(
        "Note: the T3 server restarted, and this background work was cancelled "
        "before its result was available.",
        id="server-restarted",
    ),
]


@pytest.mark.parametrize("opener", T3_NOTICE_OPENERS)
def test_real_shaped_t3_notices_stay_silent(opener, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("FRUSTRATION_HOOK_LOG", str(tmp_path / "hook.err.log"))
    prompt = opener + "\nResult: stop at the wrong synthetic fixture.\n\nNo commits yet."
    assert fchook.speaker_suppresses(prompt)[0] is True
    assert _run_hook(prompt) in ("", "{}")


@pytest.mark.parametrize("opener", T3_NOTICE_OPENERS)
@pytest.mark.parametrize("correction", [
    "Relayed owner correction: use the second parser, as I said earlier.",
    "Worker result: fixture completed.\n\nWait, why are you selecting the old parser again?",
    "Worker result: fixture completed.\n\nNo, that is wrong; select the second parser.",
    "Worker result: fixture completed.\n\nStop editing the parser settings.",
])
def test_t3_notice_followed_by_live_correction_still_fires(opener, correction, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("FRUSTRATION_HOOK_LOG", str(tmp_path / "hook.err.log"))
    prompt = opener + "\n" + correction
    assert fchook.speaker_suppresses(prompt)[0] is False
    assert "FRUSTRATION SIGNAL DETECTED" in _run_hook(prompt)


@pytest.mark.parametrize("prompt", [
    "Delegated task node:synthetic-1 (Parser check) [completed]: is wrong; stop it.",
    "Delegated task node:synthetic-1 (Parser check) [completed]. Stop using it.",
    "Delegated task node:synthetic-1 asked a question incorrectly; stop it.",
    "That update on pull request #42 which T3 Code is watching for you is wrong.",
    "The thread you launched is wrong; stop it.",
    "Your agent header is wrong: " + T3_AGENT_HEADER,
])
def test_t3_notice_mentions_and_inline_complaints_still_fire(prompt):
    assert fchook.speaker_suppresses(prompt)[0] is False
    assert "FRUSTRATION SIGNAL DETECTED" in _run_hook(prompt)
