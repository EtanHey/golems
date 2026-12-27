"""Exercise the Bash hook with invented files. Only approved moves actually run."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

HOOK = Path(__file__).resolve().parents[1] / "hooks/secret-read-guard-pretooluse.py"


@pytest.fixture
def world(tmp_path):
    home = tmp_path.resolve()
    repo = home / "repo"
    folder = home / ".config/tool"
    folder.mkdir(parents=True, mode=0o700)
    folder.parent.chmod(0o700)
    repo.mkdir()
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "SECRET_READ_GUARD_LEDGER": str(home / "ledger")}
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env=env, capture_output=True)
    for name in ("a.env", "b.env", "notes"):
        (repo / name).write_bytes(name.encode() + b"\n")
        (repo / name).chmod(0o600)
    return home, repo, folder, env


def check(world, command, *, allow=False, simulate=None):
    _, repo, _, env = world
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)}
    argv = [sys.executable, "-B", str(HOOK)]
    if simulate:
        argv = [sys.executable, "-B", __file__, simulate]
    result = subprocess.run(argv, input=json.dumps(payload), cwd=repo, env=env,
                            capture_output=True, text=True, timeout=20)
    response = json.loads(result.stdout)
    if allow:
        assert result.returncode == 0 and response == {}
    else:
        assert result.returncode == 2 and response["decision"] == "block"
        assert "could not" not in response["reason"].lower()
        return response["reason"]


@pytest.mark.parametrize("form", ["file", "folder", "two"])
def test_repair(world, form):
    home, repo, folder, env = world
    names = ["a.env", "b.env"] if form == "two" else ["a.env"]
    if form == "two":
        folder = folder / "nested"
        folder.mkdir(mode=0o700)
    dest = folder / names[0] if form == "file" else folder
    command = "mv -n " + " ".join(str(repo / name) for name in names) + " " + str(dest)
    if form == "folder":
        command = command.replace(str(home) + "/", "~/") + "/"
    check(world, command, allow=True)
    subprocess.run(["/bin/sh", "-c", command], check=True, cwd=repo, env=env)
    for name in names:
        path = folder / name
        assert not (repo / name).exists()
        assert path.read_bytes() == name.encode() + b"\n"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        for read in (f"cat {path}", f"cp {path} {home}/notes", f"grep demo {path}"):
            check(world, read)


@pytest.mark.parametrize("separator", ["\u00a0", "\f", "\v", "\x1c", "\x85", "\u2028", "\u2029"])
@pytest.mark.parametrize("position", ["operands", "option"])
def test_non_shell_whitespace(world, separator, position):
    _, repo, folder, _ = world
    after_option = separator if position == "option" else " "
    between = separator if position == "operands" else " "
    check(world, f"mv -n{after_option}{repo}/a.env{between}{folder}")


@pytest.mark.parametrize("separator", ["\t", "   "])
def test_plain_separators(world, separator):
    _, repo, folder, _ = world
    check(world, separator.join(["mv", "-n", str(repo / "a.env"), str(folder)]), allow=True)


@pytest.mark.parametrize("command", [
    "mv {a} {d}", "mv -f {a} {d}", "mv -nv {a} {d}", "mv -n -n {a} {d}",
    "mv -n {a} {d} && true", "mv -n {a} {d}; true", "mv -n {a} {d} | cat",
    "mv -n {a} {d} > out", "mv -n {a} {d}\ntrue", "mv -n {a} {d}\n",
    "sudo mv -n {a} {d}", "env mv -n {a} {d}", "X=1 mv -n {a} {d}",
    "command mv -n {a} {d}", "/bin/mv -n {a} {d}", "sh -c 'mv -n {a} {d}'",
    "mv -n {a} $HOME/.config/tool", "mv -n {a} $(pwd)", "mv -n {r}/*.env {d}",
    "mv -n a.env {d}", "mv -n {a} {d}/other.env", "mv -n {a} {d}/notes",
    "mv -n {a} /tmp", "mv -n {a} {h}/.config", "mv -n {a} {d}/missing/",
    "mv -n {a} {d}/missing/a.env", "mv -n {a} {r}/notes {d}",
    "mv -n {a} {r}/missing.env {d}", "mv -n {a} {r}/b.env {d}/a.env",
    "mv -n {a} {a} {d}", "mv -n {a} {d}/../tool", "mv -n {a}/ {d}",
    "mv -n {r}/../repo/a.env {d}", "mv -n {a} {d}/a.env/", "ln -n {a} {d}",
])
def test_syntax_and_paths(world, command):
    home, repo, folder, _ = world
    check(world, command.format(a=repo / "a.env", r=repo, d=folder, h=home))


@pytest.mark.parametrize("case", [
    "other_repo", "home_repo", "link_folder", "link_parent", "public", "occupied",
    "dangling", "source_link", "hard_link", "outside", "reverse", "non_file",
    "owner", "volume", "coverage", "literal", "not_config", "missing_folder",
])
def test_filesystem(world, case):
    home, repo, folder, _ = world
    source = repo / "a.env"
    dest = folder / source.name
    simulate = None
    if case == "other_repo":
        (folder / ".git").write_text("gitdir: elsewhere\n")
    elif case == "home_repo":
        (home / ".git").mkdir()
    elif case in ("link_folder", "link_parent"):
        link = folder if case == "link_folder" else folder.parent
        real = link.rename(link.with_name("actual"))
        link.symlink_to(real, target_is_directory=True)
    elif case == "public":
        folder.chmod(0o755)
    elif case == "occupied":
        dest.touch()
    elif case == "dangling":
        dest.symlink_to(home / "missing")
    elif case == "source_link":
        source.symlink_to(source.rename(repo / "real.env"))
    elif case == "hard_link":
        os.link(source, repo / "alias")
    elif case == "outside":
        source = source.rename(home / source.name)
    elif case == "reverse":
        source = source.rename(dest)
        folder = repo
    elif case == "non_file":
        (repo / "dir.env").mkdir()
        source = f"{source} {repo}/dir.env"
    elif case == "literal":
        folder = folder / "$tool"
        folder.mkdir(mode=0o700)
    elif case == "not_config":
        folder = home / "other/tool"
        folder.mkdir(parents=True, mode=0o700)
    elif case == "missing_folder":
        folder = folder / "missing/a.env"
    else:
        simulate = case
    assert "links or moves" in check(world, f"mv -n {source} {folder}", simulate=simulate)


if __name__ == "__main__":
    # Run the same entry point with one fact changed, without chown or a second mount.
    import runpy
    sys.path.insert(0, str(HOOK.parent))
    sys.path.insert(0, str(HOOK.parents[2] / "_shared"))
    import secret_shell

    case = sys.argv[1]
    original = Path.stat

    def changed(path, *args, **kwargs):
        info = original(path, *args, **kwargs)
        if path == Path.home() / ".config/tool":
            fields = list(info)
            fields[stat.ST_UID if case == "owner" else stat.ST_DEV] += 1
            return os.stat_result(fields)
        return info

    if case == "coverage":
        secret_shell._covered = lambda ctx, path: False
    else:
        Path.stat = changed
    runpy.run_path(str(HOOK), run_name="__main__")
