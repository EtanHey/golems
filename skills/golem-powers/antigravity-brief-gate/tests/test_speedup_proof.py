"""Use 6, Neon's throwaway proof of a speed-up, through the real hook over stdin.

Fail-first: on the gate before use 6, check 3 refuses every brief in PASSES.
"""
import json

import pytest

from test_antigravity_brief_gate import DELEGATE, HARD_RULES, MARKER, ROOT, agy, allowed, denied, env, run, write  # noqa: F401

NEON = "gemini-4-neon"
RULES = f"Read and follow {HARD_RULES}"
USE = "This is a throwaway proof of a speed-up (Antigravity use 6)."
BASELINE = "Baseline, measured today: 840 ms."
BUILD = "Build it with `cargo build --release` and time the import again."
FORM = "\n".join([RULES, USE, BASELINE, BUILD])


def neon(task):
    return agy(task, model=NEON)


PASSES = {
    "form": FORM,
    "marks-and-case": f"{RULES}\n- **{USE.upper()}**\n1. _Baseline, measured on 23 Dec over 20 runs:_ 2.4 s\n{BUILD}",
    "rules-pasted-whole": f"{HARD_RULES.read_text()}\n{USE}\n{BASELINE}\n{BUILD}",
}


@pytest.mark.parametrize("name", PASSES)
def test_the_form_may_build(env, name):  # noqa: F811
    allowed(run(env, DELEGATE, neon(PASSES[name])))


def test_the_form_may_build_from_a_brief_file_and_on_every_dispatch_tool(env):  # noqa: F811
    path = write(env["cwd"] / "proof.md", f"{HARD_RULES.read_text()}\n{USE}\n{BASELINE}\n{BUILD}\n")
    allowed(run(env, DELEGATE, neon(f"Read and follow {path}"), launcher=True))
    target = {"providerInstanceId": "antigravity", "model": NEON}
    allowed(run(env, DELEGATE, {"task": FORM, "target": json.dumps(target)}))
    allowed(run(env, "mcp__t3-code__create_threads", {"threads": [{"prompt": FORM, "target": target}]}))
    allowed(run(env, "mcp__t3-code__t3_thread_launch",
                {"title": "x", "message": FORM, "modelSelection": {"instanceId": "antigravity", "model": NEON}}))


NO_BASELINE, NO_RULES, NO_NEON = "no measured baseline", "not the whole hard-rules file", "no Neon model"


@pytest.mark.parametrize("build", [BUILD, "Write it as a script and time it."])
@pytest.mark.parametrize("task, model, thing, line", [
    (FORM.replace(BASELINE, ""), NEON, NO_BASELINE, "Baseline, measured today: 840 ms."),
    (FORM.replace(BASELINE, "Baseline, measured today: not yet."), NEON, NO_BASELINE, "Baseline, measured today: 840 ms."),
    (FORM.replace(RULES, MARKER), NEON, NO_RULES, RULES),
    (FORM, "gemini-4-hydrogen", NO_NEON, NEON),
    (FORM, None, NO_NEON, NEON),
])
def test_a_missing_thing_is_named_with_its_line(env, build, task, model, thing, line):  # noqa: F811
    target = {"model": model} if model else {}
    reason = denied(run(env, DELEGATE, agy(task.replace(BUILD, build), **target)), "6 is a throwaway proof", thing, line)
    assert [t for t in (NO_BASELINE, NO_RULES, NO_NEON) if t in reason] == [thing] and "3 asks" not in reason, reason


@pytest.mark.parametrize("use", ["", "Build a throwaway proof of a speed-up.", f"We follow the rule: {USE}"])
def test_a_build_without_the_use_line_is_refused_with_text_that_passes(env, use):  # noqa: F811
    reason = denied(run(env, DELEGATE, neon(FORM.replace(USE, use))), "3 asks for a build")
    assert "6 is a" not in reason
    allowed(run(env, DELEGATE, neon("\n".join([*reason.splitlines()[-3:], BUILD]))))


@pytest.mark.parametrize("command", ["git push -u origin HEAD", "gh pr create --draft", "rm -rf target", "rm -f -R target"])
def test_a_command_a_proof_never_runs_is_refused(env, command):  # noqa: F811
    denied(run(env, DELEGATE, neon(f"{FORM}\nThen `{command}`.")), "6 is a throwaway proof", command[:5])


@pytest.mark.parametrize("line, check", [
    ("Copy .env.local first.", "1 names a secrets file"), ("Run npm install.", "2 asks for an install"),
    ("Run npm run dev.", "4 asks for a dev server"),
])
def test_a_proof_never_lifts_the_other_checks(env, line, check):  # noqa: F811
    denied(run(env, DELEGATE, neon(f"{FORM}\n{line}")), check)


@pytest.mark.parametrize("task", [
    "Third voice on a PR. It follows a throwaway proof of a speed-up from 2.4 s to 0.6 s. Would you hold it? Write nothing.",
    "Write the narration script on how a throwaway proof of a speed-up saved a week, and why nobody ran git push.",
    "Design help: a card that lists each throwaway proof of a speed-up. Write nothing.",
])
def test_other_uses_that_mention_a_proof_are_judged_as_before(env, task):  # noqa: F811
    allowed(run(env, DELEGATE, neon(f"{RULES}\n{task}")))
    reason = denied(run(env, DELEGATE, neon(f"{RULES}\n{task}\nnpm run build")), "3 asks for a build")
    assert "6 is a" not in reason


def test_the_routing_skill_gives_the_same_lines():
    text = (ROOT / "skills/golem-powers/agent-routing/SKILL.md").read_text()
    assert USE in text and BASELINE in text
