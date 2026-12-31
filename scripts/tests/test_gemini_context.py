import json
import os
from pathlib import Path
import subprocess
import importlib.util
import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/install-gemini-context.sh"
TEMPLATE = ROOT / "templates/gemini/GEMINI.md"


def fixture(tmp_path):
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    home.mkdir()
    repo.mkdir()
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"projects": {"example": {"path": str(repo)}}}))
    return home, repo, registry


def run(home, registry, *args, timeout=None):
    return subprocess.run(["bash", str(SCRIPT), "--host", "mbp", "--home", str(home),
                           "--registry", str(registry), *args], capture_output=True, text=True, timeout=timeout)


def git(repo, *args, check=True):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    result = subprocess.run(["git", "-C", str(repo), *args], env=env,
                            capture_output=True, check=check)
    return result.returncode, result.stdout, result.stderr


def snapshot(repo):
    dest = repo / "GEMINI.md"
    return (dest.read_bytes() if dest.exists() else None,
            git(repo, "status", "--porcelain", "-uall", check=False))


@pytest.mark.parametrize("case", ["tracked", "deleted", "visible", "stale", "nested", "broken", "redirect"])
def test_git_refusal_preserves_context_and_status(tmp_path, monkeypatch, case):
    home, repo, registry = fixture(tmp_path)
    monkeypatch.setenv("HOME", str(home))
    git(repo, "init", "-q")
    if case == "nested":
        repo = repo / "subfolder"
        repo.mkdir()
        registry.write_text(json.dumps({"projects": {"example": {"path": str(repo)}}}))
    if case in ("tracked", "deleted", "stale"):
        for name in ("CLAUDE.md", "GEMINI.md"):
            (repo / name).write_bytes(b"stale copy\r\n")
        if case != "stale":
            git(repo, "add", "GEMINI.md")
        if case == "deleted":
            (repo / "GEMINI.md").unlink()
    if case == "broken":
        (repo / ".git/HEAD").write_text("broken\n")
    if case == "redirect":
        git(home, "init", "-q")
        (home / ".gitignore").write_text("GEMINI.md\n")
        monkeypatch.setenv("GIT_DIR", str(home / ".git"))
        monkeypatch.setenv("GIT_WORK_TREE", str(home))
        monkeypatch.setenv("GIT_INDEX_FILE", str(home / ".git/index"))
    before = snapshot(repo)
    assert (before[1][0] != 0) == (case == "broken")
    result = run(home, registry, "--apply")
    assert snapshot(repo) == before
    action = "SKIP-TRACKED" if case in ("tracked", "deleted") else "REVIEW-VISIBLE"
    assert result.returncode == 0 and f"example\t{action}\t" in result.stdout
    if case == "broken":
        assert "example" in result.stderr and "git" in result.stderr.lower()


@pytest.mark.parametrize("case", ["ignored", "force-visible", "force-tracked"])
def test_git_allowed_writes(tmp_path, monkeypatch, case):
    home, repo, registry = fixture(tmp_path)
    monkeypatch.setenv("HOME", str(home))
    git(repo, "init", "-q")
    args = []
    if case == "ignored":
        (repo / ".gitignore").write_text("GEMINI.md\n")
    else:
        args = ["--force-repo", "example"]
        if case == "force-tracked":
            (repo / "GEMINI.md").write_bytes(b"project guidance")
            git(repo, "add", "GEMINI.md")
    before = snapshot(repo)
    result = run(home, registry, "--apply", *args)
    assert result.returncode == 0 and (repo / "GEMINI.md").read_bytes() == TEMPLATE.read_bytes()
    if case == "ignored":
        assert snapshot(repo)[1] == before[1]


@pytest.mark.parametrize("case", ["repeat", "unknown", "conflict"])
def test_exclude_repo(tmp_path, monkeypatch, case):
    home, repo, registry = fixture(tmp_path)
    monkeypatch.setenv("HOME", str(home))
    git(repo, "init", "-q")
    (repo / ".gitignore").write_text("GEMINI.md\n")
    registry.write_text(json.dumps({"projects": {n: {"path": str(repo)}
                                                 for n in ("alias", "example", "second")}}))
    args = {"repeat": ["--exclude-repo", "second"], "unknown": ["--exclude-repo", "unknown"],
            "conflict": ["--force-repo", "example"]}[case]
    before = snapshot(repo)
    result = run(home, registry, "--apply", "--exclude-repo", "example", *args)
    assert snapshot(repo) == before
    if case == "repeat":
        assert result.returncode == 0
        for name in ("alias", "example", "second"):
            assert f"{name}\tSKIP-EXCLUDED\t" in result.stdout
    else:
        assert result.returncode == 2 and not (home / ".gemini").exists()
        assert ("must exist" if case == "unknown" else "both") in result.stderr


def test_dry_run_and_apply_are_separate_and_idempotent(tmp_path):
    home, repo, registry = fixture(tmp_path)
    assert run(home, registry).returncode == 0
    assert not (repo / "GEMINI.md").exists()
    assert not (home / ".gemini").exists()
    assert run(home, registry, "--apply").returncode == 0
    assert (repo / "GEMINI.md").read_bytes() == TEMPLATE.read_bytes()
    agent = home / ".gemini/antigravity-cli/agents/gatherer.md"
    assert agent.exists() and agent.stat().st_mode & 0o777 == 0o600
    worker = home / ".gemini/antigravity-cli/agents/brain-worker/agent.md"
    assert worker.read_bytes() == (ROOT / "templates/gemini/agents/brain-worker.md").read_bytes()
    assert worker.stat().st_mode & 0o777 == 0o600
    video_qa = home / ".gemini/antigravity-cli/agents/video-qa.md"
    assert video_qa.read_bytes() == (ROOT / "templates/gemini/agents/video-qa.md").read_bytes()
    assert video_qa.stat().st_mode & 0o777 == 0o600
    shell_worker = home / ".gemini/antigravity-cli/agents/shell-worker.md"
    assert shell_worker.read_bytes() == (ROOT / "templates/gemini/agents/shell-worker.md").read_bytes()
    assert shell_worker.stat().st_mode & 0o777 == 0o600
    assert run(home, registry, "--apply").returncode == 0
    assert not list(home.glob(".golems/backups/gemini-md/*/*"))
    assert run(home, registry, "--check").returncode == 0


def test_agents_only_renders_dependency_without_touching_repo_context(tmp_path):
    home, repo, registry = fixture(tmp_path)
    original = b"# Project context\n"
    (repo / "GEMINI.md").write_bytes(original)
    assert run(home, registry, "--apply", "--agents-only").returncode == 0
    assert (repo / "GEMINI.md").read_bytes() == original
    gatherer = home / ".gemini/antigravity-cli/agents/gatherer.md"
    worker_dir = home / ".gemini/antigravity-cli/agents/brain-worker"
    assert f"agents: [{json.dumps(str(worker_dir))}]" in gatherer.read_text()
    assert "inheritMcp: false" in gatherer.read_text().split("---", 2)[1]
    assert (worker_dir / "agent.md").exists()
    video_qa = home / ".gemini/antigravity-cli/agents/video-qa.md"
    assert video_qa.read_bytes() == (ROOT / "templates/gemini/agents/video-qa.md").read_bytes()
    assert "inheritMcp: false" in video_qa.read_text().split("---", 2)[1]
    shell_worker = home / ".gemini/antigravity-cli/agents/shell-worker.md"
    assert shell_worker.read_bytes() == (ROOT / "templates/gemini/agents/shell-worker.md").read_bytes()
    assert run(home, registry, "--apply", "--agents-only").returncode == 0
    assert not list(home.glob(".golems/backups/gemini-md/*/*"))


def test_dependency_path_escapes_quotes_and_spaces(tmp_path):
    home, repo, registry = fixture(tmp_path)
    quoted = tmp_path / 'home "quoted" space'
    home.rename(quoted)
    assert run(quoted, registry, "--apply", "--agents-only").returncode == 0
    gatherer = quoted / ".gemini/antigravity-cli/agents/gatherer.md"
    line = next(line for line in gatherer.read_text().splitlines() if line.startswith("agents:"))
    assert json.loads(line.removeprefix("agents: ")) == [
        str(quoted / ".gemini/antigravity-cli/agents/brain-worker")
    ]


def test_worker_directory_symlink_refuses_entire_pair_install(tmp_path):
    home, repo, registry = fixture(tmp_path)
    agents = home / ".gemini/antigravity-cli/agents"
    agents.mkdir(parents=True)
    external = tmp_path / "external-worker"
    external.mkdir()
    (external / "agent.md").write_bytes(b"keep original")
    (agents / "brain-worker").symlink_to(external, target_is_directory=True)
    result = run(home, registry, "--agents-only", "--apply")
    assert result.returncode != 0 and "symlink destination refused" in result.stderr
    assert (external / "agent.md").read_bytes() == b"keep original"
    assert not (agents / "gatherer.md").exists()


def test_stale_claude_copy_is_backed_up_byte_for_byte(tmp_path):
    home, repo, registry = fixture(tmp_path)
    original = "# First Boot\nbrain_recall(mode=\"context\")\n"
    (repo / "CLAUDE.md").write_text(original)
    (repo / "GEMINI.md").write_text(original)
    assert "yes" in run(home, registry).stdout
    assert run(home, registry, "--apply").returncode == 0
    backups = list(home.glob(".golems/backups/gemini-md/*/example-*-GEMINI.md"))
    assert len(backups) == 1 and backups[0].read_text() == original
    assert backups[0].stat().st_mode & 0o777 == 0o600


def test_repo_specific_content_requires_named_force(tmp_path):
    home, repo, registry = fixture(tmp_path)
    original = "# Project design\n" + "project-specific guidance\n" * 446
    (repo / "GEMINI.md").write_text(original)
    result = run(home, registry, "--apply")
    assert result.returncode == 0 and "REVIEW" in result.stdout
    assert (repo / "GEMINI.md").read_text() == original
    assert run(home, registry, "--apply", "--force-repo", "example").returncode == 0
    assert (repo / "GEMINI.md").read_bytes() == TEMPLATE.read_bytes()


def test_global_ritual_is_flagged_without_modifying_anything(tmp_path):
    home, repo, registry = fixture(tmp_path)
    global_file = home / ".gemini/GEMINI.md"
    global_file.parent.mkdir()
    global_file.write_text("# First Boot\nBoot timer: 30 seconds\n")
    assert run(home, registry, "--check").returncode == 1
    assert run(home, registry, "--apply").returncode == 1
    assert global_file.read_text() == "# First Boot\nBoot timer: 30 seconds\n"
    assert not (repo / "GEMINI.md").exists()


def test_repo_ritual_check_is_read_only(tmp_path):
    home, repo, registry = fixture(tmp_path)
    (repo / "GEMINI.md").write_text("brain_recall ( mode = 'context')\n")
    result = run(home, registry, "--check")
    assert result.returncode == 1 and "yes" in result.stdout
    assert not (home / ".gemini").exists()


def test_symlink_destination_is_skipped(tmp_path):
    assert SCRIPT.exists()
    home, repo, registry = fixture(tmp_path)
    target = tmp_path / "external"
    target.write_text("outside")
    (repo / "GEMINI.md").symlink_to(target)
    result = run(home, registry, "--apply", "--force-repo", "example")
    assert result.returncode == 0 and "SKIP-SYMLINK" in result.stdout
    assert target.read_text() == "outside"


def test_lead_persona_installs_separately_from_gatherer(tmp_path):
    home, repo, registry = fixture(tmp_path)
    persona = tmp_path / "lead.md"
    persona.write_text("# Lead First Boot\n")
    assert run(home, registry, "--apply", "--lead-persona", str(persona), "--lead-agent", "example-lead").returncode == 0
    assert (home / ".claude/agents/example-lead.md").read_bytes() == persona.read_bytes()
    assert "First Boot" not in (repo / "GEMINI.md").read_text()


def test_invalid_input_does_not_partially_apply(tmp_path):
    home, repo, registry = fixture(tmp_path)
    registry.write_text(json.dumps({"projects": {"example": {"path": str(repo)}, "bad": {"path": "relative"}}}))
    assert run(home, registry, "--apply").returncode != 0
    assert not (repo / "GEMINI.md").exists() and not (home / ".gemini").exists()


def test_check_and_force_are_scoped_to_registered_repos(tmp_path):
    home, repo, registry = fixture(tmp_path)
    assert run(home, registry, "--apply", "--check").returncode != 0
    assert run(home, registry, "--force-repo", "unknown").returncode != 0
    assert not (repo / "GEMINI.md").exists()


def test_global_clean_context_is_kept_and_custom_agent_is_backed_up(tmp_path):
    home, repo, registry = fixture(tmp_path)
    agent = home / ".gemini/antigravity-cli/agents/gatherer.md"
    agent.parent.mkdir(parents=True)
    agent.write_bytes(b"existing-agent\r\n")
    global_file = home / ".gemini/GEMINI.md"
    global_file.write_bytes(b"# Lean global context\r\n")
    assert run(home, registry, "--apply").returncode == 0
    assert global_file.read_bytes() == b"# Lean global context\r\n"
    assert next(home.glob(".golems/backups/gemini-md/*/gatherer-*.md")).read_bytes() == b"existing-agent\r\n"


def test_long_repo_context_is_reviewed_even_when_equal_to_claude(tmp_path):
    home, repo, registry = fixture(tmp_path)
    original = '# Project-specific documentation\n' + 'Project-specific guidance\n' * 446
    (repo / 'CLAUDE.md').write_text(original)
    (repo / 'GEMINI.md').write_text(original)
    result = run(home, registry, '--apply')
    assert 'REVIEW' in result.stdout
    assert (repo / 'GEMINI.md').read_text() == original


def test_unsafe_backup_is_refused_before_any_write(tmp_path):
    home, repo, registry = fixture(tmp_path)
    newer = tmp_path / 'newer'
    newer.mkdir()
    old = 'generic context\n'
    (repo / 'CLAUDE.md').write_text(old)
    (repo / 'GEMINI.md').write_text(old)
    registry.write_text(json.dumps({'projects': {'a-new': {'path': str(newer)}, 'z-old': {'path': str(repo)}}}))
    external = tmp_path / 'external-backups'
    external.mkdir()
    (home / '.golems').symlink_to(external)
    result = run(home, registry, '--apply')
    assert result.returncode != 0
    assert not (newer / 'GEMINI.md').exists()
    assert (repo / 'GEMINI.md').read_text() == old


@pytest.mark.parametrize("ritual", ["# First Boot\n", "Boot timer: 30 seconds\n", "Timer for boot: 30 seconds\n"])
def test_independent_ritual_branches(tmp_path, ritual):
    home, repo, registry = fixture(tmp_path)
    (repo / "GEMINI.md").write_text(ritual)
    assert run(home, registry, "--check").returncode == 1


@pytest.mark.parametrize("clean", ["brain_recall", "brain_recall(query='context')", "Retry timers are configured in bootstrap.ts", "watchdog reboot timer", "On first boot the device initializes", "first boot of the device"])
def test_ritual_mentions_and_device_boot_are_clean(tmp_path, clean):
    home, repo, registry = fixture(tmp_path)
    (repo / "GEMINI.md").write_text(clean)
    result = run(home, registry, "--check")
    assert result.returncode == 0 and "example\tREVIEW\t1\t1\tno" in result.stdout


def test_short_genuine_context_and_force_are_scoped(tmp_path):
    home, repo, registry = fixture(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    registry.write_text(json.dumps({"projects": {"example": {"path": str(repo)}, "other": {"path": str(other)}}}))
    for path in (repo, other):
        (path / "GEMINI.md").write_text("# Real repository instructions\n")
        (path / "CLAUDE.md").write_text("# Different shared instructions\n")
    assert run(home, registry, "--apply").returncode == 0
    assert (repo / "GEMINI.md").read_text() == "# Real repository instructions\n"
    assert run(home, registry, "--apply", "--force-repo", "example").returncode == 0
    assert (repo / "GEMINI.md").read_bytes() == TEMPLATE.read_bytes()
    assert (other / "GEMINI.md").read_text() == "# Real repository instructions\n"


@pytest.mark.parametrize("lines,action", [(200, "REPLACE"), (201, "REVIEW")])
def test_matching_context_threshold(tmp_path, lines, action):
    home, repo, registry = fixture(tmp_path)
    original = b"Repo guidance\n" * lines
    for name in ("CLAUDE.md", "GEMINI.md"):
        (repo / name).write_bytes(original)
    result = run(home, registry, "--apply")
    assert result.returncode == 0 and action in result.stdout
    assert (repo / "GEMINI.md").read_bytes() == (TEMPLATE.read_bytes() if lines == 200 else original)


@pytest.mark.parametrize("same_path", [True, False])
def test_case_insensitive_aliases_keep_one_original_backup_per_destination(tmp_path, same_path):
    home, repo, registry = fixture(tmp_path)
    other = repo if same_path else tmp_path / "other"
    other.mkdir(exist_ok=True)
    registry.write_text(json.dumps({"projects": {"Example": {"path": str(repo)}, "example": {"path": str(other)}}}))
    for path in {repo, other}:
        (path / "GEMINI.md").write_bytes(b"Original\r\n")
        (path / "CLAUDE.md").write_bytes(b"Original\r\n")
    result = run(home, registry, "--apply")
    assert result.returncode == 0
    backups = list(home.glob(".golems/backups/gemini-md/*/*"))
    assert len(backups) == (1 if same_path else 2)
    assert len({p.name.casefold() for p in backups}) == len(backups)
    assert all(p.read_bytes() == b"Original\r\n" for p in backups)


@pytest.mark.parametrize("mode", [(), ("--check",), ("--apply",)])
@pytest.mark.parametrize("parent", [False, True])
def test_symlinks_are_rows_and_other_repos_continue(tmp_path, mode, parent):
    home, repo, registry = fixture(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    (external / "GEMINI.md").write_bytes(b"untouched")
    if parent:
        linked = tmp_path / "linked"
        linked.symlink_to(external, target_is_directory=True)
        repo = linked
    else:
        (repo / "GEMINI.md").symlink_to(external / "GEMINI.md")
    registry.write_text(json.dumps({"projects": {"example": {"path": str(repo)}, "other": {"path": str(other)}}}))
    result = run(home, registry, *mode)
    assert result.returncode == 0
    assert "example\tSKIP-SYMLINK" in result.stdout and "other\tCREATE" in result.stdout
    assert (external / "GEMINI.md").read_bytes() == b"untouched"
    assert (other / "GEMINI.md").exists() == (mode == ("--apply",))


@pytest.mark.parametrize("line", ["**First Boot:** start", "- First boot: start", "On First Boot: start"])
def test_first_boot_directives(tmp_path, line):
    home, repo, registry = fixture(tmp_path)
    (repo / "GEMINI.md").write_text("Intro\n" + line)
    assert run(home, registry, "--check").returncode == 1


@pytest.mark.parametrize("line", [
    "it fails on the first boot of a new Mac", "measured first boot time",
    "See First Boot: setup", "- First boot of the device", "**First Boot** the machine",
    "On first boot a disk check runs",
])
def test_first_boot_prose(tmp_path, line):
    home, repo, registry = fixture(tmp_path)
    (repo / "GEMINI.md").write_text(line)
    assert run(home, registry, "--check").returncode == 0


@pytest.mark.parametrize("call, expected", [
    ("brain_recall(query='context', mode='boot')", 1),
    ("brain_recall(\n query=lookup('x'),\n mode = 'boot', limit=1)", 1),
    ("brain_recall(query='mode=boot', other_mode=1)", 0),
    ("brain_recall(query=lookup(mode='x'))", 0),
    ("brain_recall(query='x')\nother(mode='boot')", 0),
    ("brain_recall(query=the user's question)\nThen brain_recall(mode='boot')", 1),
    ("brain_recall( don't forget\nbrain_recall(mode='boot')", 1),
])
def test_recall_arguments(tmp_path, call, expected):
    home, repo, registry = fixture(tmp_path)
    (repo / "GEMINI.md").write_text(call)
    assert run(home, registry, "--check").returncode == expected


def test_unclosed_recall_calls(tmp_path):
    home, repo, registry = fixture(tmp_path)
    (repo / "GEMINI.md").write_text("brain_recall(" * 80000)
    assert run(home, registry, "--check", timeout=10).returncode == 0


@pytest.mark.parametrize("mode, expected", [("--check", 1), ("--apply", 0)])
def test_linked_ritual(tmp_path, mode, expected):
    home, repo, registry = fixture(tmp_path)
    target = tmp_path / "target"
    target.write_bytes(b"# First Boot\n")
    link = repo / "GEMINI.md"
    link.symlink_to(target)
    result = run(home, registry, mode, "--force-repo", "example")
    assert result.returncode == expected
    assert "example\tSKIP-SYMLINK\t1\t1\tyes" in result.stdout
    assert link.is_symlink() and target.read_bytes() == b"# First Boot\n"


@pytest.mark.parametrize("kind, reason", [
    ("broken", "No such file"), ("loop", "Too many levels"),
    ("directory", "regular file"), ("pipe", "regular file"), ("large", "too large"),
])
def test_skipped_link_reason(tmp_path, kind, reason):
    home, repo, registry = fixture(tmp_path)
    target = tmp_path / "target"
    link = repo / "GEMINI.md"
    link.symlink_to(target)
    if kind == "loop":
        target.symlink_to(link)
    elif kind == "directory":
        target.mkdir()
    elif kind == "pipe":
        os.mkfifo(target)
    elif kind == "large":
        with target.open("wb") as stream:
            stream.truncate(1024 * 1024 + 1)
    result = run(home, registry, "--check", timeout=10)
    assert result.returncode == 0 and "example\tSKIP-SYMLINK" in result.stdout
    assert "example" in result.stderr and reason in result.stderr


def test_link_device_is_rejected_before_open(tmp_path, monkeypatch, capsys):
    module = installer()
    link = tmp_path / "GEMINI.md"
    link.symlink_to(tmp_path / "device")
    original = Path.stat

    def device_stat(path, **kwargs):
        if path == link:
            return os.stat_result((module.stat.S_IFCHR,) + (0,) * 9)
        return original(path, **kwargs)

    monkeypatch.setattr(Path, "stat", device_stat)
    assert module.read_link(link, "example") == b""
    assert "not a regular file" in capsys.readouterr().err


def test_changed_since_planning(tmp_path, capsys):
    dest = tmp_path / "context"
    dest.write_bytes(b"edited")
    with pytest.raises(ValueError, match="destination changed since planning"):
        installer().apply([(dest, b"new", "context", b"old")], tmp_path / "backup")
    assert dest.read_bytes() == b"edited" and not (tmp_path / "backup").exists()
    assert capsys.readouterr().out.splitlines() == ["destination\tresult", f"{dest}\tUNCHANGED"]


def test_failure_result_table(tmp_path, monkeypatch, capsys):
    module = installer()
    first, second, last = (tmp_path / n for n in ("first", "second", "new/last"))
    first.write_bytes(b"old")
    replace = os.replace

    def fail_commit_and_restore(source, dest):
        if dest == last or (dest == first and first.read_bytes() == b"new"):
            raise OSError("injected failure")
        return replace(source, dest)

    monkeypatch.setattr(module.os, "replace", fail_commit_and_restore)
    plans = [(first, b"new", "first", b"old"), (second, b"new", "second", None),
             (last, b"new", "last", None)]
    with pytest.raises(OSError, match="rollback failed"):
        module.apply(plans, tmp_path / "backup")
    assert capsys.readouterr().out.splitlines() == [
        "destination\tresult", f"{first}\tROLLBACK-FAILED",
        f"{second}\tROLLED-BACK", f"{last}\tUNCHANGED",
    ]
    assert (tmp_path / "backup/first").read_bytes() == b"old"
    assert last.parent.is_dir() and not last.exists() and not second.exists()


def installer():
    spec = importlib.util.spec_from_file_location("installer", ROOT / "scripts/install-gemini-context.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_readonly_later_directory_prevents_all_writes(tmp_path):
    home, repo, registry = fixture(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    registry.write_text(json.dumps({"projects": {"a": {"path": str(repo)}, "z": {"path": str(other)}}}))
    other.chmod(0o555)
    try:
        result = run(home, registry, "--apply")
        assert result.returncode != 0 and "repo\taction" in result.stdout
        assert not (repo / "GEMINI.md").exists() and not (home / ".gemini").exists()
    finally:
        other.chmod(0o755)


def test_mid_commit_failure_restores_old_bytes_and_removes_created_files(tmp_path, monkeypatch, capsys):
    module = installer()
    first, created, last = (tmp_path / n for n in ("first", "created", "last"))
    first.write_bytes(b"original\r\n")
    last.write_bytes(b"last original")
    plans = [(first, b"new", "first", first.read_bytes()), (created, b"new", "created", None), (last, b"new", "last", last.read_bytes())]
    replace = module.os.replace
    def fail_last(source, dest):
        if Path(dest) == last:
            raise OSError("injected rename failure")
        return replace(source, dest)
    monkeypatch.setattr(module.os, "replace", fail_last)
    with pytest.raises(OSError, match="injected rename failure"):
        module.apply(plans, tmp_path / "backups")
    assert first.read_bytes() == b"original\r\n" and last.read_bytes() == b"last original"
    assert not created.exists() and not list(tmp_path.glob(".gemini-context-*"))
    assert "ROLLED-BACK" in capsys.readouterr().out
    assert (tmp_path / "backups/first").read_bytes() == b"original\r\n"


def test_backup_collision_and_verification_abort_before_replace(tmp_path, monkeypatch):
    module = installer()
    dest = tmp_path / "GEMINI.md"
    dest.write_bytes(b"original")
    backup = tmp_path / "backups"
    backup.mkdir()
    existing = backup / "saved"
    existing.write_bytes(b"earlier original")
    with pytest.raises(FileExistsError):
        module.apply([(dest, b"new", "saved", b"original")], backup)
    assert existing.read_bytes() == b"earlier original" and dest.read_bytes() == b"original"
    existing.unlink()
    read_bytes = Path.read_bytes
    def corrupt_backup(path):
        return b"corrupt" if path == existing else read_bytes(path)
    monkeypatch.setattr(Path, "read_bytes", corrupt_backup)
    with pytest.raises(ValueError, match="backup verification"):
        module.apply([(dest, b"new", "saved", b"original")], backup)
    assert dest.read_bytes() == b"original"


@pytest.mark.parametrize("readonly", ["file", "backup"])
def test_readonly_replacement_or_backup_root_is_prevalidated(tmp_path, readonly):
    home, repo, registry = fixture(tmp_path)
    original = b"stale\r\n"
    (repo / "GEMINI.md").write_bytes(original)
    (repo / "CLAUDE.md").write_bytes(original)
    locked = repo / "GEMINI.md" if readonly == "file" else home / ".golems/backups/gemini-md"
    if readonly == "backup":
        locked.mkdir(parents=True)
    locked.chmod(0o444 if readonly == "file" else 0o555)
    try:
        result = run(home, registry, "--apply")
        assert result.returncode != 0 and "repo\taction" in result.stdout
        assert (repo / "GEMINI.md").read_bytes() == original and not (home / ".gemini").exists()
    finally:
        locked.chmod(0o644 if readonly == "file" else 0o755)


def test_force_on_second_alias_applies_once(tmp_path):
    home, repo, registry = fixture(tmp_path)
    registry.write_text(json.dumps({"projects": {"a": {"path": str(repo)}, "z": {"path": str(repo)}}}))
    (repo / "GEMINI.md").write_bytes(b"genuine short content")
    result = run(home, registry, "--apply", "--force-repo", "z")
    assert result.returncode == 0 and "SKIP-DUPLICATE" in result.stdout
    assert (repo / "GEMINI.md").read_bytes() == TEMPLATE.read_bytes()
    backups = list(home.glob(".golems/backups/gemini-md/*/*"))
    assert len(backups) == 1 and backups[0].read_bytes() == b"genuine short content"


def test_staging_failure_commits_nothing(tmp_path, monkeypatch):
    module = installer()
    first, last = tmp_path / "first", tmp_path / "last"
    first.write_bytes(b"original")
    original_stage = module.stage
    def fail_last(path, data):
        if path == last:
            raise OSError("injected staging failure")
        return original_stage(path, data)
    monkeypatch.setattr(module, "stage", fail_last)
    with pytest.raises(OSError, match="staging failure"):
        module.apply([(first, b"new", "first", b"original"), (last, b"new", "last", None)], tmp_path / "backups")
    assert first.read_bytes() == b"original" and not last.exists()
    assert not list(tmp_path.glob(".gemini-context-*"))
