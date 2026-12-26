"""secret-read-guard: a session may read back its own saved command output.

When a command prints more than fits, the harness saves the whole output as
<project>/<session>/tool-results/<name>.txt beside the transcript
<project>/<session>.jsonl and tells the agent to read that file. The guard
refused it, because the file lies in a session folder. Only a plain file
directly in the caller's own tool-results folder is readable; the folder is
derived from transcript_path alone. A sub-agent's payload carries the parent's
transcript_path, so it reads the parent session's tool-results folder.
Fixtures are synthetic files in a scratch home; shell text reaches the hook as
JSON on stdin and never runs.
"""
import os
from pathlib import Path

import pytest

from test_private_dirs import OTHER, OWN, SLUG, fill, payload, run, verdict, why, world  # noqa: F401 (fixture)

OWN_STEM = OWN[:-len(".jsonl")]
OTHER_STEM = OTHER[:-len(".jsonl")]
LINKED_RESULTS = "33333333-2222-4333-8444-555555555555"
LINKED_SESSION = "44444444-2222-4333-8444-555555555555"
HOSTS = pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])


@pytest.fixture
def results(world):
    home, repo = world["home"], world["repo"]
    projects = home / ".claude/projects"
    res = projects / SLUG / OWN_STEM / "tool-results"
    other_res = projects / SLUG / OTHER_STEM / "tool-results"
    files = {
        res / "b1x2y3z.txt": "line one of a long output\n",
        res / "deep/inner.txt": "one folder too deep\n",
        other_res / "b9q8w7.txt": "another session's output\n",
        projects / SLUG / OWN_STEM / "subagents/agent-a1.jsonl": '{"type": "user"}\n',
        projects / SLUG / OWN_STEM / "subagents/agent-a1/tool-results/s1.txt": "nested output\n",
        projects / OWN_STEM / "tool-results/top.txt": "a folder one level up\n",
        projects / SLUG / "tool-results/x.txt": "a project's own tool-results-named folder\n",
        home / ".codex/sessions/2026/12/19/rollout-1/tool-results/c1.txt": "codex-shaped output\n",
        home / ".codex/archived_sessions/rollout-0/tool-results/c0.txt": "codex-shaped output\n",
    }
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (res / "to-other.txt").symlink_to(other_res / "b9q8w7.txt")
    (res / "to-repo.txt").symlink_to(repo / "README.md")
    (repo / "out-link.txt").symlink_to(res / "b1x2y3z.txt")
    # sessions whose tool-results folder, or whole session folder, links to another session's
    (projects / SLUG / LINKED_RESULTS).mkdir()
    (projects / SLUG / LINKED_RESULTS / "tool-results").symlink_to(other_res)
    (projects / SLUG / LINKED_SESSION).symlink_to(projects / SLUG / OTHER_STEM)
    world.update({
        "res": str(res / "b1x2y3z.txt"), "resdir": str(res), "other_res": str(other_res / "b9q8w7.txt"),
        "tilde_res": f"~/.claude/projects/{SLUG}/{OWN_STEM}/tool-results/b1x2y3z.txt",
    })
    return world


def put(world, text):
    for key in ("tilde_res", "other_res", "resdir", "res"):
        text = text.replace("{" + key + "}", world[key])
    return (fill(world, text).replace("{stem}", OWN_STEM).replace("{other_stem}", OTHER_STEM)
            .replace("{repo}", str(world["repo"])))


def bash(world, command, codex=False, **kw):
    return run(payload(world, "Bash", {"command": put(world, command)}, **kw), codex=codex)


ALLOW = [
    "cat {res}",
    "head -50 {res}",
    "tail -n 20 {res}",
    "sed -n 1,40p {res}",
    "wc -l {res}",
    "grep -n line {res}",
    "cat {tilde_res}",
    "cat {resdir}/../tool-results/b1x2y3z.txt",
    "python3 -c \"print(open('{res}').read())\"",
    "python3 -c \"print(open('{tilde_res}').read())\"",
]


@HOSTS
@pytest.mark.parametrize("command", ALLOW)
def test_own_saved_output_is_readable_from_the_shell(results, command, codex):
    proc = bash(results, command, codex=codex)
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


@pytest.mark.parametrize("tool,tool_input", [
    ("Read", {"file_path": "{res}"}),
    ("Read", {"file_path": "{resdir}/../tool-results/b1x2y3z.txt"}),
    ("Grep", {"pattern": "line", "path": "{res}", "output_mode": "content"}),
])
def test_own_saved_output_is_readable_with_tools(results, tool, tool_input):
    body = {k: put(results, v) for k, v in tool_input.items()}
    proc = run(payload(results, tool, body))
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


def test_a_sub_agent_reads_the_parent_sessions_output(results):
    # A sub-agent's payload carries agent_id and the parent's transcript_path.
    proc = run(payload(results, "Read", {"file_path": results["res"]}, agent_type="general-purpose"))
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


DENY = [
    # another session's output, and other files of the own session folder
    "cat {other_res}",
    "cat ~/.claude/projects/{slug}/{other_stem}/tool-results/b9q8w7.txt",
    "cat ~/.claude/projects/{slug}/{stem}/subagents/agent-a1.jsonl",
    "cat ~/.claude/projects/{slug}/{stem}/subagents/agent-a1/tool-results/s1.txt",
    # the folder, globs, listings, recursive searches, deeper paths
    "ls {resdir}",
    "ls {res}/..",
    "cat {resdir}/*.txt",
    "cat {resdir}/b1x2y3z.tx?",
    "rg line {resdir}",
    "grep -r line {resdir}",
    "find {resdir} -name '*.txt'",
    "cat {resdir}/deep/inner.txt",
    "ls {resdir}/deep",
    "cat {resdir}/../../{other_stem}/tool-results/b9q8w7.txt",
    "cat {resdir}/../../{other}",
    # links: a link there that leads out, and a link elsewhere that leads in
    "cat {resdir}/to-other.txt",
    "cat {resdir}/to-repo.txt",
    "cat {repo}/out-link.txt",
    # one command or piece of code naming the own output and another session's file
    "cat {res} {other_res}",
    "cat {res} {other}",
    "python3 -c \"print(open('{res}').read() + open('{other_res}').read())\"",
    "python3 -c \"import os; print(os.listdir('{resdir}'))\"",
]


@HOSTS
@pytest.mark.parametrize("command", DENY)
def test_everything_else_stays_refused(results, command, codex):
    proc = bash(results, command, codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)


@pytest.mark.parametrize("tool,tool_input", [
    ("Read", {"file_path": "{other_res}"}),
    ("Read", {"file_path": "{resdir}"}),
    ("Read", {"file_path": "{resdir}/deep/inner.txt"}),
    ("Read", {"file_path": "{resdir}/deep"}),
    ("Read", {"file_path": "{resdir}/to-other.txt"}),
    ("Read", {"file_path": "{repo}/out-link.txt"}),
    ("Glob", {"pattern": "*.txt", "path": "{resdir}"}),
    ("Glob", {"pattern": "{resdir}/b1x2y3z.tx?"}),
    ("Grep", {"pattern": "line", "path": "{resdir}", "output_mode": "content"}),
])
def test_tools_stay_refused_outside_the_one_file(results, tool, tool_input):
    body = {k: put(results, v) for k, v in tool_input.items()}
    proc = run(payload(results, tool, body))
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


def _with_transcript(world, value):
    body = payload(world, "Read", {"file_path": world["res"]})
    if value is None:
        del body["transcript_path"]
    else:
        body["transcript_path"] = value
    return body


@pytest.mark.parametrize("transcript", [
    None,
    "",
    f"{SLUG}/{OWN}",                               # relative
    "{home}/.claude/projects/{slug}/{stem}",       # no .jsonl
    "{home}/.claude/projects/{slug}/{stem}.json",  # another suffix
    "{home}/.claude/projects/{slug}/{stem}.jsonx",  # another suffix of the same length
    "{repo}/{slug}/{stem}.jsonl",                   # outside the session folders
], ids=["missing", "empty", "relative", "no-suffix", "json", "jsonx", "outside"])
def test_no_valid_transcript_gives_no_permission(results, transcript):
    value = None if transcript is None else put(results, transcript)
    proc = run(_with_transcript(results, value))
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


@pytest.mark.parametrize("transcript,target", [
    # a sub-agent's own log as transcript: one level deeper than a session
    ("{home}/.claude/projects/{slug}/{stem}/subagents/agent-a1.jsonl",
     "{home}/.claude/projects/{slug}/{stem}/subagents/agent-a1/tool-results/s1.txt"),
    # a transcript directly in the projects folder: one level too shallow
    ("{home}/.claude/projects/{stem}.jsonl", "{home}/.claude/projects/{stem}/tool-results/top.txt"),
    # a transcript with no session name: its folder would be the project's
    ("{home}/.claude/projects/{slug}/.jsonl", "{home}/.claude/projects/{slug}/tool-results/x.txt"),
    # Codex keeps no tool-results folder: a Codex transcript gives nothing
    ("{home}/.codex/sessions/2026/12/19/rollout-1.jsonl",
     "{home}/.codex/sessions/2026/12/19/rollout-1/tool-results/c1.txt"),
    # a Codex archived transcript: two parts below its own folder, not below the Claude one
    ("{home}/.codex/archived_sessions/rollout-0.jsonl",
     "{home}/.codex/archived_sessions/rollout-0/tool-results/c0.txt"),
    # the own tool-results folder, or the own session folder, links to another session's
    ("{home}/.claude/projects/{slug}/" + LINKED_RESULTS + ".jsonl",
     "{home}/.claude/projects/{slug}/" + LINKED_RESULTS + "/tool-results/b9q8w7.txt"),
    ("{home}/.claude/projects/{slug}/" + LINKED_SESSION + ".jsonl",
     "{home}/.claude/projects/{slug}/" + LINKED_SESSION + "/tool-results/b9q8w7.txt"),
], ids=["subagent-log", "too-shallow", "no-name", "codex", "codex-archived", "linked-results", "linked-session"])
def test_only_a_session_transcript_shape_gives_a_folder(results, transcript, target):
    body = payload(results, "Read", {"file_path": put(results, target)})
    body["transcript_path"] = put(results, transcript)
    assert verdict(run(body)) == "deny"
    body = payload(results, "Bash", {"command": "cat " + put(results, target)})
    body["transcript_path"] = put(results, transcript)
    assert verdict(run(body, codex=True)) == "deny"


@pytest.mark.parametrize("command", [
    "rm {target}",
    "mv {target} {repo}/moved.txt",
    "cp {repo}/README.md {target}",
    "echo hi > {target}",
    "truncate -s 0 {target}",
])
def test_writes_get_the_own_transcript_verdict(results, command):
    on_output = bash(results, command.replace("{target}", "{res}"))
    on_transcript = bash(results, command.replace("{target}", "{own}"))
    assert verdict(on_output) == verdict(on_transcript), on_output.stdout + on_transcript.stdout


def test_the_refusal_names_own_saved_output(results):
    proc = bash(results, "cat {other_res}")
    assert verdict(proc) == "deny"
    assert ("Your own transcript and your own saved command output stay readable by their exact paths"
            in why(proc))


def _secret_paths():
    import sys
    from test_private_dirs import SKILL
    sys.path.insert(0, str(SKILL / "hooks"))
    import secret_paths
    return SKILL, secret_paths


@pytest.fixture
def linked(results, monkeypatch):
    # HOME is a link to the made-up home; the payload names everything through
    # the link, so the file's real path lies in the folder's real spelling.
    link = results["base"] / "linked-home"
    link.symlink_to(results["home"])
    monkeypatch.setenv("HOME", str(link))
    projects = link / ".claude/projects" / SLUG
    return {"transcript": str(projects / OWN),
            "own": str(projects / OWN_STEM / "tool-results/b1x2y3z.txt"),
            "other": str(projects / OTHER_STEM / "tool-results/b9q8w7.txt")}


def _linked_run(results, linked, target, host):
    if host == "read":
        body = payload(results, "Read", {"file_path": linked[target]})
    else:
        body = payload(results, "Bash", {"command": "cat " + linked[target]})
    body["transcript_path"] = linked["transcript"]
    return run(body, codex=host == "codex")


@pytest.mark.parametrize("host", ["read", "claude", "codex"])
def test_a_linked_home_still_reads_its_own_output(results, linked, host):
    proc = _linked_run(results, linked, "own", host)
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


@pytest.mark.parametrize("host", ["read", "claude", "codex"])
def test_a_linked_home_still_cannot_read_another_sessions_output(results, linked, host):
    proc = _linked_run(results, linked, "other", host)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


def test_the_list_keeps_tool_results_inside_the_session_folders(results):
    import json
    SKILL, secret_paths = _secret_paths()
    data = json.loads((SKILL / "secret-files.json").read_text())
    assert data["tool_results_dirs"] == ["~/.claude/projects"]
    data["tool_results_dirs"] = ["~/.claude"]
    with pytest.raises(ValueError):
        secret_paths.SecretList(data, str(results["home"]))
    assert os.path.isfile(results["res"]) and Path(results["resdir"]).is_dir()
