"""Use 6, Neon's throwaway proof of a speed-up, through the real hook over stdin.

Fail-first: on the gate before use 6, check 3 refuses every brief in PASSES.
"""
import json
import shutil

import pytest

import test_antigravity_brief_gate as gate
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


@pytest.mark.parametrize("runner", ["pnpm exec", "npx --no-install", "yarn"])
def test_runner_vite_build_needs_complete_proof(env, runner):  # noqa: F811
    form = FORM.replace("cargo build --release", runner + " vite build")
    allowed(run(env, DELEGATE, neon(form)))
    denied(run(env, DELEGATE, neon(form.replace(USE, ""))), "3 asks for a build")
    denied(run(env, DELEGATE, neon(form.replace(BASELINE, ""))), "6 is a throwaway proof")


@pytest.mark.parametrize("suffix", ["", " dev", " serve", " preview", " --host", " build-site", " build/"])
def test_runner_vite_build_does_not_cover_a_server(env, suffix):  # noqa: F811
    form = FORM.replace("cargo build --release", "pnpm exec vite build")
    denied(run(env, DELEGATE, neon(f"{form}\nRun `pnpm exec vite{suffix}`.")), "4 asks for a dev server")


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


def test_a_line_that_only_forbids_a_command_is_refused_and_told_to_go(env):  # noqa: F811
    denied(run(env, DELEGATE, neon(f"{FORM}\nNever git push.")), "even one that only forbids it")


# ---- Codex round 1: an example or a mentioned file never opens the build check ----

REVIEW = f"{RULES}\nReview how this gate reads a brief.\n{BUILD}"
EXAMPLES = {
    "fence": f"```text\n{USE}\n{BASELINE}\n```",
    "tildes": f"~~~\n{USE}\n```\n{BASELINE}\n~~~",
    "unclosed": f"```\n{USE}\n{BASELINE}",
    "longer-fence": f"````md\n```\n{USE}\n```\n{BASELINE}\n````",
    "in-a-list": f"- the form:\n  ```\n  {USE}\n  {BASELINE}\n  ```",
    "list-mark-inside": f"```\n- ```\n{USE}\n{BASELINE}\n```",
    "in-a-quote": f"> ```\n> {USE}\n> {BASELINE}\n> ```",
    # Codex round 2
    "quoted-fence-inside": f"```md\n> ```\n{USE}\n{BASELINE}\n```",
    "quoted-fence-inside-two": f"~~~~text\n```md\n> ```\n{USE}\n{BASELINE}\n```\n~~~~",
    "quoted-lines": f"> {USE}\n> {BASELINE}",
    "indented": f"\n    {USE}\n    {BASELINE}",
    "tab-indented": f"\n\t{USE}\n\t{BASELINE}",
    "indented-in-a-list": f"-     {USE}\n-     {BASELINE}",
    "after-a-closed-fence": f"```\nx\n```\n{USE}\n{BASELINE}",
    "after-a-fence-mid-line": f"The form is fenced (```text).\n{USE}\n{BASELINE}",
}


@pytest.mark.parametrize("name", EXAMPLES)
def test_a_fenced_example_is_not_a_proof(env, name):  # noqa: F811
    reason = denied(run(env, DELEGATE, neon(f"{REVIEW}\n{EXAMPLES[name]}")), "3 asks for a build")
    assert "6 is a" not in reason


def test_a_file_that_is_only_mentioned_gives_neither_line(env):  # noqa: F811
    path = write(env["cwd"] / "form.md", f"{USE}\n{BASELINE}\n")
    denied(run(env, DELEGATE, neon(f"{REVIEW}\nReference only: {path}")), "3 asks for a build")
    denied(run(env, DELEGATE, neon(f"{REVIEW}\n{USE}\nReference only: {path}")), NO_BASELINE)
    allowed(run(env, DELEGATE, neon(f"{REVIEW}\nRead and follow {path}")))


@pytest.mark.parametrize("example", ["```\nRead and follow {}\n```", "> Read and follow {}", "\n    Read and follow {}",
                                     "```\nx\n```\nRead and follow {}"])
def test_an_example_assigns_no_form_file(env, example):  # noqa: F811
    path = write(env["cwd"] / "form.md", f"{USE}\n{BASELINE}\n")
    denied(run(env, DELEGATE, neon(f"{REVIEW}\n{example.format(path)}")), "3 asks for a build")


@pytest.mark.parametrize("name", EXAMPLES)
def test_an_example_in_an_assigned_file_is_not_a_proof(env, name):  # noqa: F811
    path = write(env["cwd"] / "review.md", f"# Review\n{EXAMPLES[name]}\n")
    denied(run(env, DELEGATE, neon(f"{REVIEW}\nRead and follow {path}")), "3 asks for a build")


@pytest.mark.parametrize("name", EXAMPLES)
def test_a_quoted_baseline_does_not_complete_a_proof(env, name):  # noqa: F811
    example = EXAMPLES[name].replace(USE, "x")
    denied(run(env, DELEGATE, neon(f"{RULES}\n{USE}\n{BUILD}\n{example}")), "6 is a throwaway proof", NO_BASELINE)


def test_a_form_after_a_code_block_is_refused_with_text_that_passes_at_the_top(env):  # noqa: F811
    task = f"```sh\ncargo build\n```\n{RULES}\n{USE}\n{BASELINE}"
    reason = denied(run(env, DELEGATE, neon(task)), "3 asks for a build", "at the top, at the left edge, before any code block")
    allowed(run(env, DELEGATE, neon("\n".join([*reason.splitlines()[-3:], task]))))


@pytest.mark.parametrize("task", [
    f"{RULES}\n{USE}\n{BASELINE}\n```sh\ncargo build\n```",
    f"# Task\n\n{RULES}\n\n{USE}\n\n{BASELINE} Median of 20 runs.\n\n- run:\n  ```sh\n  cargo build\n  ```",
    f"* {USE}\n+ {BASELINE}\n2) {RULES}\n{BUILD}",
    FORM.replace("\n", "\r\n"),
])
def test_the_form_at_the_top_passes(env, task):  # noqa: F811
    allowed(run(env, DELEGATE, neon(task)))


# ---- Codex round 1: only the Neon ids in standards/model-roles.json ----

ROLES = json.loads((ROOT / "standards/model-roles.json").read_text())
NEON_IDS = ROLES["roles"]["gemini.judgment"]["t3_delegate"]["models"]


@pytest.mark.parametrize("model", NEON_IDS)
def test_each_listed_neon_id_passes(env, model):  # noqa: F811
    allowed(run(env, DELEGATE, agy(FORM, model=model)))


@pytest.mark.parametrize("model", ["nonneon", "gemini-4-neon-x", "GEMINI-4-NEON", ["gemini-4-neon"]])
def test_an_id_that_is_not_listed_is_refused(env, model):  # noqa: F811
    denied(run(env, DELEGATE, agy(FORM, model=model)), NO_NEON)


def catalog(models):
    return json.dumps({"roles": {"gemini.judgment": {"t3_delegate": {"models": models}}}})


@pytest.mark.parametrize("roles", [None, "not json", "{}", "[]", catalog({NEON: False}), catalog([NEON, None]),
                                   catalog([NEON, ""]), catalog([]), catalog(NEON)])
def test_without_a_readable_role_file_only_a_proof_is_refused(env, tmp_path, monkeypatch, roles):  # noqa: F811
    tree = tmp_path / "tree"
    for name in ("antigravity-brief-gate/hooks", "secret-read-guard", "agent-routing/references"):
        shutil.copytree(gate.HOOK.parents[2] / name, tree / "skills/golem-powers" / name)
    if roles is not None:
        write(tree / "standards/model-roles.json", roles)
    monkeypatch.setattr(gate, "HOOK", tree / "skills/golem-powers/antigravity-brief-gate/hooks" / gate.HOOK.name)
    denied(run(env, DELEGATE, neon(FORM)), "6 is a throwaway proof", "missing, unreadable or malformed")
    allowed(run(env, DELEGATE, neon(f"{RULES}\nDesign help: review the spacing. Write nothing.")))
    denied(run(env, DELEGATE, neon(f"{RULES}\n{BUILD}")), "3 asks for a build")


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
    text = (ROOT / "skills/golem-powers/agent-routing/references/antigravity-uses.md").read_text()
    assert USE in text and BASELINE in text
