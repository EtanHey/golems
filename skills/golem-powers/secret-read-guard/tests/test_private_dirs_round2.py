"""Session folders, Codex round 2 on #1655: each finding's falsifier, refused.

Every case is the reviewer's falsifier rebuilt on the synthetic home from
test_private_dirs (OTHER is a sibling transcript, OWN the payload's own
transcript_path). Shell text reaches the hook as JSON on stdin and never runs.
Each deny case has a near-miss allow beside it.
"""
import pytest

from test_private_dirs import SLUG, fill, payload, run, verdict, world  # noqa: F401 (fixture)
from test_private_dirs_round1 import scripts  # noqa: F401 (fixture)


def bash(world, command, codex=False, cwd=None):
    return run(payload(world, "Bash", {"command": fill(world, command).replace(
        "{patterns}", str(world["base"] / "patterns.txt"))}, cwd=cwd), codex=codex)


def monitor(world, command, cwd=None):
    return run(payload(world, "Monitor", {"command": fill(world, command)}, cwd=cwd))


HOSTS = pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])


@pytest.fixture
def patterns(world):
    (world["base"] / "patterns.txt").write_text("user\n")  # outside the home
    return world


# 1. A pattern file is no search root: with no target, a recursive search walks
#    the current folder.
@HOSTS
@pytest.mark.parametrize("command", [
    "rg -f {patterns}",
    "grep -r -f {patterns}",
    "grep -rf {patterns}",
    "rg --file={patterns}",
    "grep -r --file {patterns}",
])
def test_1_pattern_file_search_from_above_is_refused(patterns, command, codex):
    proc = bash(patterns, command, codex=codex, cwd=patterns["home"] / ".claude")
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


@HOSTS
def test_1_pattern_file_search_after_cd_is_refused(patterns, codex):
    proc = bash(patterns, "cd ~/.claude && rg -f {patterns}", codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


@HOSTS
@pytest.mark.parametrize("command,where", [
    ("rg -f {patterns}", "repo"),
    ("grep -r -f {patterns}", "repo"),
    ("rg -f {patterns} CLAUDE.md", "claude"),
    ("grep -f {patterns}", "claude"),  # not recursive: it reads stdin
    ("rg -f {patterns} .", "repo"),
])
def test_1_near_misses_stay_allowed(patterns, command, where, codex):
    cwd = patterns["repo"] if where == "repo" else patterns["home"] / ".claude"
    proc = bash(patterns, command, codex=codex, cwd=cwd)
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


# 2. tar -C: a source that is a session folder, or lies in one, is refused.
@HOSTS
@pytest.mark.parametrize("command", [
    "tar -C ~/.claude -cf x projects",
    "tar -C ~/.claude -cf x projects/{slug}",
    "tar -C ~/.codex -cf x sessions",
    "tar -C ~/.codex -czf x.tgz archived_sessions",
    "tar -cf x -C ~/.claude projects",
])
def test_2_tar_sources_under_C_are_refused(world, command, codex):
    proc = bash(world, command, codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


@HOSTS
@pytest.mark.parametrize("command", [
    "tar -C ~/.claude -cf x skills",
    "tar -C ~/.claude -cf x CLAUDE.md",
    "tar -cf x {own}",  # the own transcript by its exact path
])
def test_2_near_misses_stay_allowed(world, command, codex):
    proc = bash(world, command, codex=codex)
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


# 3. The entry point is found before options and script arguments.
@HOSTS
@pytest.mark.parametrize("command", [
    "python3 -E script.py",
    "python3 script.py -p demo",
    "python3 -m script",
    "python3 -W ignore script.py",
    "python3 -X dev script.py",
    "python3 -uE script.py --eval x",
])
def test_3_named_script_entry_points_are_checked(scripts, command, codex):
    proc = bash(scripts, command, codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


@HOSTS
@pytest.mark.parametrize("command", [
    "python3 -E -c \"print(open('{other}').read())\"",
    "python3 -Ic \"print(open('{other}').read())\"",
    "echo \"print(open('{other}').read())\" | python3 -E",
])
def test_3_inline_code_still_caught(world, command, codex):
    proc = bash(world, command, codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


@HOSTS
@pytest.mark.parametrize("command", [
    "python3 clean.py",
    "python3 -E clean.py",
    "python3 clean.py -p demo",
    "python3 -m clean",
    "python3 -m pytest",
    "python3 -m pytest -p no:cacheprovider",
])
def test_3_near_misses_stay_allowed(scripts, command, codex):
    proc = bash(scripts, command, codex=codex)
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


# 4. find prints names, and row (d) covers names: a find from above a session
#    folder is refused unless -maxdepth or a prune keeps it out.
@HOSTS
@pytest.mark.parametrize("command", [
    "find ~ -name '*.jsonl'",
    "find ~/.claude -name '*.md'",
    "find ~/.codex -type f",
    "find ~/.claude -maxdepth 2 -name '*.jsonl'",
    "find ~ -maxdepth 3",
    "find ~/.claude -name skills -prune -o -print",
    "find ~/.codex -path '*/sessions' -prune -o -print",
    "find ~/.claude -depth -path '*/.claude/projects' -prune -o -print",
    "find ~/.claude -newer ~/.claude/CLAUDE.md -path '*/.claude/projects' -prune -o -print",
    "find ~/.claude ! -path '*/.claude/projects' -prune -o -print",
    "find ~/.claude -name Projects -prune -o -print",
    "fd jsonl ~/.claude",
    "fd -e jsonl . ~",
])
def test_4_find_from_above_is_refused(world, command, codex):
    proc = bash(world, command, codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


@pytest.mark.parametrize("command", ["find ~ -name '*.jsonl'", "find ~/.claude -name '*.md'"])
def test_4_monitor_find_from_above_is_refused(world, command):
    proc = monitor(world, command)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


@HOSTS
def test_4_find_with_no_start_folder_walks_the_current_one(world, codex):
    proc = bash(world, "find . -name '*.jsonl'", codex=codex, cwd=world["home"] / ".claude")
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    proc = bash(world, "find -name '*.jsonl'", codex=codex, cwd=world["home"])
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


@HOSTS
@pytest.mark.parametrize("command", [
    "find ~/.claude/skills -name '*.md'",
    "find ~/.claude -maxdepth 1",
    "find ~ -maxdepth 2 -name '*.md'",
    "find ~/.claude -path '*/.claude/projects' -prune -o -name '*.md' -print",
    "find ~/.claude -name projects -prune -o -print",
    "find ~/.codex \\( -name sessions -o -name archived_sessions \\) -prune -o -type f -print",
    "find ~ -name .claude -prune -o -path '*/.codex/*sessions' -prune -o -name '*.md' -print",
    "find . -name x",
    "find . -name '*.py' -exec head {} +",
    "fd x",
    "fd -d 1 . ~/.claude",
])
def test_4_near_misses_stay_allowed(world, command, codex):
    proc = bash(world, command, codex=codex)
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


# 5. The own transcript by another spelling of the same path (a `..` segment)
#    is allowed in inline code, as in Read and cat; mixed with another file, not.
@HOSTS
@pytest.mark.parametrize("command", [
    "python3 -c \"print(open('{home}/.claude/projects/{slug}/../{slug}/"
    "11111111-2222-4333-8444-555555555555.jsonl').read())\"",
    "cat {home}/.claude/projects/{slug}/../{slug}/11111111-2222-4333-8444-555555555555.jsonl",
])
def test_5_own_transcript_with_parent_segment_is_allowed(world, command, codex):
    proc = bash(world, command, codex=codex)
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


def test_5_read_tool_agrees(world):
    path = fill(world, "{home}/.claude/projects/{slug}/../{slug}/11111111-2222-4333-8444-555555555555.jsonl")
    proc = run(payload(world, "Read", {"file_path": path}))
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


@HOSTS
@pytest.mark.parametrize("command", [
    "python3 -c \"print(open('{home}/.claude/projects/{slug}/../{slug}/"
    "11111111-2222-4333-8444-555555555555.jsonl').read()); print(open('{other}').read())\"",
    "python3 -c \"print(open('{home}/.claude/projects/{slug}/../{slug}/"
    "99999999-8888-4777-8666-555555555555.jsonl').read())\"",
    "python3 -c \"print(open('{own}/../99999999-8888-4777-8666-555555555555.jsonl').read())\"",
])
def test_5_mixed_and_sibling_stay_refused(world, command, codex):
    proc = bash(world, command, codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
