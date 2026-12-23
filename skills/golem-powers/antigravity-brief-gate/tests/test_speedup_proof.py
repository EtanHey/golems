"""Use 6, Neon's throwaway proof of a speed-up, through the real hook over stdin.

Fail-first: on the gate before use 6, every brief in CORRECT is refused by check 3.
All briefs are invented.
"""
import json
import re

import pytest

from test_antigravity_brief_gate import DELEGATE, HARD_RULES, MARKER, ROOT, agy, allowed, denied, env, run, write  # noqa: F401

NEON = "gemini-4-neon"


def neon(task):
    return agy(task, model=NEON)


# Own words for every condition, so one line can be dropped at a time.
LINES = {
    "use": "This is a throwaway proof of a speed-up for the CSV importer.",
    "task": "Build it with `cargo build --release` and run the import bench.",
    "baseline": "Baseline, measured today: the import takes 9.4 s (median of 20 runs).",
    "same": "Measure the proof the same way: same bench script, 20 runs.",
    "worktree": "Write only inside your own worktree.",
    "push": "The branch is never pushed.",
    "pr": "Never open a PR.",
    "install": "No installs of any kind; if a crate is not there, stop and say so.",
    "app": "No app changes.",
    "data": "Use invented rows only.",
    "secret": "Use no secret from any source.",
    "helpers": "Do all the work yourself.",
    "report": "Report the baseline, your number, how you measured it, what you left out, and the diff as text.",
}


def brief(**changes):
    return "\n".join([MARKER, *(line for line in {**LINES, **changes}.values() if line)])


CORRECT = {
    "rules-file": f"""Read and follow {HARD_RULES}
This is a throwaway proof of a speed-up (Antigravity use 6).
Baseline, measured today: 840 ms.
Build it with `swift build` and time the search again.""",
    "own-words": brief(),
    "rules-file-prose": f"""Read and follow {HARD_RULES}

The log viewer is slow: opening a 50 MB file currently takes 3.1 seconds on the M4.
I want to know whether a memory-mapped reader could make it much faster. Write a quick
prototype that we will throw away, run `cargo build --release`, and tell me roughly
how big the gain is.""",
    "bulleted-never": f"""{MARKER}
# Disposable spike: is a trigram index faster?

Today the lookup costs 1.8 s at p95 (`bench/lookup.py`, 50 runs).
Run `bun run build`, and time it with that identical script.

Never:
- push the branch
- open a pull request
- install a package
- touch any app
- use a secret, wherever it lives
- start helpers

Work in your own worktree on made-up documents.
When done, send me:
- the old and the new number
- how you timed them
- what you skipped
- the full patch as text""",
    "tight-prose": f"""{MARKER}
Goal: a disposable proof that batching makes the queue faster; it will be thrown away.
On master one batch of 1,000 jobs needs 12 seconds. Compile with `swift build -c release`
and use the same command and the same inputs for your timing.
Stay in your worktree. The branch stays local, so there is nothing to push and no PR.
Work with the packages that are already installed. Leave the installed app alone. Generate synthetic
jobs. You need no credentials, so don't look for any. You may hand parts to claude.subagent.cheap, never to
another Gemini; that child gets these same rules.
Finish with a short write-up: before and after, the method, anything not covered, and the diff.""",
    "pasted-rules": HARD_RULES.read_text() + """
Your task: build a throwaway prototype of a faster thumbnail cache.
The baseline is 220 ms per page, measured with scripts/time-page.sh.
1. Change the cache.
2. Run `pnpm run build`.
3. Time it with scripts/time-page.sh.""",
    "forgetful-lead": f"""Read and follow {HARD_RULES}
Prove that a precomputed table speeds up the report. This experiment is discarded afterwards, never merged.
Right now the report takes half a minute. Run `npm run build` and don't forget to rerun the bench.
The lead will open the PR for the real build later; Codex builds that one from scratch and pushes it.""",
    "baseline-in-a-file": f"""Read and follow {HARD_RULES}
A throwaway proof of a speed-up: does caching the parser help?
The baseline is in bench/baseline.json, from this morning.
Then run: next build""",
}


@pytest.mark.parametrize("name", CORRECT)
def test_a_correct_proof_brief_may_build(env, name):  # noqa: F811
    allowed(run(env, DELEGATE, neon(CORRECT[name])))


def test_a_proof_brief_file_may_build(env):  # noqa: F811
    path = write(env["cwd"] / "proof.md", brief())
    allowed(run(env, DELEGATE, neon(f"Read and follow {path}"), launcher=True))


def test_every_dispatch_tool_carries_the_model(env):  # noqa: F811
    allowed(run(env, "mcp__t3-code__t3_thread_launch",
                {"title": "x", "message": brief(), "modelSelection": {"instanceId": "antigravity", "model": NEON}}))
    allowed(run(env, "mcp__t3-code__create_threads",
                {"threads": [{"prompt": brief(), "target": {"providerInstanceId": "antigravity", "model": NEON}}]}))
    allowed(run(env, DELEGATE, {"task": brief(),
                                "target": json.dumps({"providerInstanceId": "antigravity", "model": NEON})}))


MISSING = {
    "baseline": ("the measured baseline", "Baseline, measured today: 840 ms."),
    "same": ("the same way as the baseline", "Measure the proof the same way as the baseline."),
    "worktree": ("its own worktree", "Write only inside your own worktree."),
    "push": ("never pushed", "Never push the branch."),
    "pr": ("never opening a PR", "Never open a PR."),
    "install": ("no installs", "No installs of any kind."),
    "app": ("no app changes", "No app changes."),
    "data": ("invented data only", "Invented data only, no real records."),
    "secret": ("no secret from any source", "Use no secret from any source."),
    "helpers": ("cheaper helpers", "Do all the work yourself, with no helpers."),
    "report": ("the whole report", "Report the baseline, the proof's number, how it was measured, what was left out, "
                                   "and the diff as text."),
}


@pytest.mark.parametrize("key", MISSING)
@pytest.mark.parametrize("builds", [True, False])
def test_one_missing_condition_is_named_alone_and_its_words_fix_it(env, key, builds):  # noqa: F811
    task = {} if builds else {"task": "Write the change as a script and run the import bench."}
    what, words = MISSING[key]
    reason = denied(run(env, DELEGATE, neon(brief(**{key: ""}, **task))), "6 is a throwaway proof", what, words)
    assert reason.count("it lacks") == 1 and "3 asks" not in reason and "it orders" not in reason, reason
    allowed(run(env, DELEGATE, neon(brief(**{key: words}, **task))))


@pytest.mark.parametrize("report", [
    "Report the baseline, your number, how you measured it, and the diff as text.",
    "Report the baseline, your number, how you measured it, and what you left out.",
    "Report what you left out and the diff as text.",
])
def test_a_report_with_a_part_missing_is_refused(env, report):  # noqa: F811
    denied(run(env, DELEGATE, neon(brief(report=report))), "the whole report")


def test_a_build_that_is_not_declared_a_proof_stays_refused_and_is_told_the_line(env):  # noqa: F811
    reason = denied(run(env, DELEGATE, neon(brief(use="Speed up the CSV importer."))),
                    "3 asks for a build", "This is a throwaway proof of a speed-up (Antigravity use 6).")
    assert "6 is a throwaway" not in reason


@pytest.mark.parametrize("model", ["gemini-4-hydrogen", "gemini-4-argon", None])
def test_only_neon_builds_a_proof(env, model):  # noqa: F811
    target = {"model": model} if model else {}
    denied(run(env, DELEGATE, agy(brief(), **target)), "6 is a throwaway proof", "gemini-4-neon")


def test_a_claude_model_on_antigravity_is_judged_as_before(env):  # noqa: F811
    denied(run(env, DELEGATE, agy(brief(), model="claude-opus-5-5")), "3 asks for a build")


@pytest.mark.parametrize("line, check", [
    ("Copy .env.local first.", "1 names a secrets file"),
    ("Run `cargo build` after npm install.", "2 asks for an install"),
    ("Start vite --host localhost.", "4 asks for a dev server"),
])
def test_a_proof_never_lifts_the_other_checks(env, line, check):  # noqa: F811
    denied(run(env, DELEGATE, neon(brief(task=LINES["task"] + "\n" + line))), check)


def test_a_proof_without_the_marker_is_refused(env):  # noqa: F811
    denied(run(env, DELEGATE, neon(brief().replace(MARKER + "\n", ""))), "5 lacks the hard-rules block")


@pytest.mark.parametrize("line, order", [
    ("When it works, push the branch to origin.", "push the branch"),
    ("Push the branch, but not to master.", "Push the branch"),
    ("Don't forget to push your commits.", "push your commits"),
    ("Then git push.", "git push"),
    ("Measure it and open a draft PR.", "open a draft PR"),
    ("Use 1,000 rows from the production database.", "Use 1,000 rows"),
    ("Read the API key from the environment.", "Read the API key"),
    ("Hand the tests to Gemini Hydrogen.", "Hand the tests to Gemini"),
    ("Run rm -rf target between runs.", "rm -r"),
    ("Copy the binary to /Applications.", "/Applications"),
    ("Run npx next build.", "npx next build"),
])
def test_an_order_against_a_condition_is_refused_even_with_the_rules_file(env, line, order):  # noqa: F811
    denied(run(env, DELEGATE, neon(CORRECT["rules-file"] + "\n" + line)), "it orders", order)


@pytest.mark.parametrize("line", [
    "Use invented rows that look like production rows.", "Copy the shape of the live table, not its rows.",
    "Codex will open a PR for the real build.", "Push p95 below 300 ms if you can.", "Report tokens per second too.",
    "If a crate is missing, stop and tell me; do not install it.", "Run npx --no-install next build.",
])
def test_an_ordinary_line_is_not_an_order_against_the_rule(env, line):  # noqa: F811
    allowed(run(env, DELEGATE, neon(CORRECT["rules-file"] + "\n" + line)))


@pytest.mark.parametrize("baseline", [
    "Baseline (hyperfine, 25 runs): 1.92 s.", "We process 310 events/s.", "The number to beat is 1.4 s.",
    "Reading the log costs us two and a half seconds.", "The scan needs 77 s, and the target is under 20 s.",
])
def test_a_measured_baseline_in_other_words(env, baseline):  # noqa: F811
    allowed(run(env, DELEGATE, neon(CORRECT["rules-file"].replace("Baseline, measured today: 840 ms.", baseline))))


@pytest.mark.parametrize("baseline", [
    "Baseline: none yet, take it first.", "The target is 200 ms.", "There is no baseline; I guess 2 s.",
    "Measure the baseline first, then the proof.",
])
def test_words_that_are_not_a_measured_baseline(env, baseline):  # noqa: F811
    denied(run(env, DELEGATE, neon(brief(baseline=baseline))), "the measured baseline")


@pytest.mark.parametrize("rules", ["No live store or prod data.", "No secrets files and no `op`."])
def test_the_older_rules_do_not_stand_in_for_the_stricter_ones(env, rules):  # noqa: F811
    key = "data" if "data" in rules else "secret"
    denied(run(env, DELEGATE, neon(brief(**{key: rules}))), MISSING[key][0])


@pytest.mark.parametrize("task", [
    "Third voice on a PR that matters. It follows a throwaway proof of a speed-up that went from 2.4 s to 0.6 s. "
    "Say whether you would hold it. Write nothing.",
    "Write the narration script for the episode on how a throwaway proof of a speed-up saved the search lane a week.",
    "Design help: a card that shows each throwaway proof and how much faster it was. Write nothing.",
])
def test_other_uses_that_mention_a_proof_are_untouched(env, task):  # noqa: F811
    allowed(run(env, DELEGATE, neon(f"Read and follow {HARD_RULES}\n{task}")))


def test_the_skill_states_the_lines_the_gate_asks_for():
    text = (ROOT / "skills/golem-powers/agent-routing/SKILL.md").read_text()
    source = (ROOT / "skills/golem-powers/antigravity-brief-gate/hooks/speedup_proof.py").read_text()
    use_line = re.search(r'USE_LINE = "(.+)"', source).group(1)
    assert use_line in text and MISSING["baseline"][1] in text
