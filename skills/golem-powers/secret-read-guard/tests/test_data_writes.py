"""Regression cases sent as JSON to the real hook. The shell text never runs."""
import pytest

from test_private_dirs import SKILL, payload, run, verdict, world  # noqa: F401


@pytest.mark.parametrize("command", [
    "printf '%s\\n' 'Read $DEMO_API_KEY from the environment.' > notes.txt",
    "cat > notes.txt <<'DOC'\nRead $DEMO_API_KEY or $(cat .env) as documented.\nDOC",
    "cat > notes.txt <<'DOC'\nSee ~/notes/<name>.md.\nDOC",
])
def test_literal_data_write(world, command):
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


_NOTE = "printf '### note names $DEMO_API_KEY - %s\\n' \"$(date)\" >> notes.md"


@pytest.mark.parametrize("command", [
    _NOTE,
    f"git status; {_NOTE}",
    f"cd docs && {_NOTE}",
    f"{_NOTE}\n{_NOTE}",
    "echo '### note names $DEMO_API_KEY' \"$(date)\" >> notes.md",
])
def test_mixed_literal_note_words(world, command):
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


@pytest.mark.parametrize("command", [
    "printf 'echo hi\\x0a' > x.sh; sh x.sh",
    "printf 'count %d\\n' 3 >> notes.md",
    "echo -n 'echo hi' > x.sh; sh x.sh",
])
def test_unmodeled_printer_output_allows_harmless_text(world, command):
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


@pytest.mark.parametrize("command", [
    "printf 'echo $DEMO_API_KEY\\x0a' > x.sh; sh x.sh",
    "echo -n 'echo $DEMO_API_KEY' > x.sh; sh x.sh",
    "echo 'echo $DEMO_API_KEY\\n' > x.sh; sh x.sh",
    "printf 'echo $DEMO_API_KEY %d\\n' 1 > x.sh; sh x.sh",
    "printf '%b' 'echo $DEMO_API_KEY' > x.sh; sh x.sh",
    "printf 'echo $DEMO_API_KEY\\n' > >(sh)",
    "exec 3> >(sh); printf 'echo $DEMO_API_KEY\\n' >&3",
    'echo "$DEMO_API_KEY"\'\'',
    "printf '$DEMO_API_KEY' > \"$OUT\"",
])
def test_literal_exemption_requires_tracked_output(world, command):
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


@pytest.mark.parametrize("entry", ["docs", "secret", "linked-secret"])
def test_search_below_the_parent_of_a_listed_file(world, entry):
    codex_root = world["home"] / ".codex"
    (codex_root / "auth.json").write_text('{"token":"synthetic-fixture"}')
    adapters = codex_root / "skills/pr-loop/adapters"
    adapters.mkdir(parents=True)
    (adapters / "capabilities.yaml").write_text("capabilities: []\n")
    if entry == "secret":
        (adapters / "auth.json").write_text('{"token":"synthetic-fixture"}')
    elif entry == "linked-secret":
        (adapters / "example.md").symlink_to(codex_root / "auth.json")
    command = "rg capabilities ~/.codex/skills/pr-loop/adapters"
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == ("allow" if entry == "docs" else "deny"), proc.stdout + proc.stderr


@pytest.mark.parametrize("command", [
    "printf '%s\\n' \"$DEMO_API_KEY\" > notes.txt",
    "printf 'note - %s\\n' $DEMO_API_KEY >> notes.txt",
    "printf 'note - %s\\n' 'text '\"$DEMO_API_KEY\" >> notes.txt",
    "echo $'note - $DEMO_API_KEY' >> notes.txt",
    "echo 'note - $DEMO_API_KEY' | cat",
    "eval \"printf '$DEMO_API_KEY' > notes.txt\"",
    "bash -c \"printf '$DEMO_API_KEY' > notes.txt\"",
    "sh -c \"printf '%s' '$DEMO_API_KEY' > notes.txt\"",
    "bash <<DOC\nprintf '$DEMO_API_KEY' > notes.txt\nDOC",
    "cat > notes.txt <<DOC\n$(cat .env)\nDOC",
    "sh <<'DOC'\ncat .env\nDOC",
    "python3 <<'DOC'\nprint(open('.env').read())\nDOC",
    "ssh fixture.invalid <<'DOC'\ncat .env\nDOC",
    "cat > program.sh <<'DOC'\ncat .env\nDOC\nsh program.sh",
    "cat <<'DOC' | python3\nprint(open('.env').read())\nDOC",
    "printf '%s' 'print(open(\".env\").read())' | python3",
    "printf 'echo %s; cat .env\\n' \"$N\" > a.sh; bash a.sh",
    'echo "cd $PWD && cat .env" > run.sh && bash run.sh',
    'echo \'echo a\' > a.sh; echo "echo $N; cat .env" >> a.sh; bash a.sh',
    "python3 -c \"print(open('.env').read())\"",
    "python3 -c \"from pathlib import Path; print(list((Path.home() / '.claude' / 'projects').iterdir()))\"",
    "python3 scripts/read-session.py",
])
def test_executed_reads_stay_refused(world, command):
    repo = world["repo"]
    (repo / ".env").write_text("DEMO_API_KEY=synthetic-fixture\n")
    (repo / "scripts").mkdir()
    (repo / "scripts/read-session.py").write_text(
        "from pathlib import Path\nprint(list((Path.home() / '.claude' / 'projects').iterdir()))\n"
    )
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


@pytest.mark.parametrize("runner,root,extra,expected", [
    ("node --test", "home", "", "allow"),
    ("node --test", "home", "require('fs').readdirSync(sessions);", "deny"),
    ("node --test", "home", "inspect(sessions);", "deny"),
    ("node", "home", "", "deny"),
    ("node --test", "other", "", "deny"),
    ("cd . && node --test", "home", "", "allow"),
    ("FIXTURE=demo node --test", "home", "", "deny"),
    ("export FIXTURE=demo; node --test", "home", "", "deny"),
    ("env node --test", "home", "", "deny"),
    ("NODE_OPTIONS='--import=fixture-only' node --test", "home", "", "deny"),
], ids=["path-only", "listing", "unknown-use", "without-test-mode", "different-root",
        "literal-cd", "assignment-prefix", "earlier-export", "env-prefix", "inline-import"])
def test_temporary_home_path(world, runner, root, extra, expected):
    repo = world["repo"]
    (repo / "test").mkdir()
    (repo / "test/read-fence.test.js").write_text(
        "const home = mkdtempSync('/fixture-home-');\n"
        f"const sessions = join({root}, '.claude', 'projects');\n"
        + extra
    )
    command = f"{runner} test/read-fence.test.js"
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == expected, proc.stdout + proc.stderr


@pytest.mark.parametrize("command", [
    "cat > hello.py <<'DOC'\nprint('hello')\nDOC\npython3 hello.py",
    "cat > body.md <<'DOC'\nhello\nDOC\nnode scripts/check.mjs body.md",
    "cat > notes.md <<'DOC'\nhello\nDOC\npython3 tool.py \"$(date)\"",
    "cat > notes.md <<'DOC'\nhello\nDOC\nbash scripts/x.sh \"$N\"",
    "cat > notes.md <<'DOC'\ncat .env\nDOC\nbash scripts/x.sh < notes.md",
    "cat > notes.md <<'DOC'\ncat .env\nDOC\ncat > program <<'DOC'\necho hello\nDOC\nsh program",
])
def test_generated_data_does_not_count_as_executed_code(world, command):
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


@pytest.mark.parametrize("route, allows, refuses", [
    ("python3 -B program", "print('hello')", "print(open('.env').read())"),
    ("python3 - < program", "print('hello')", "print(open('.env').read())"),
    ("python3 -B < program", "print('hello')", "print(open('.env').read())"),
    ("bash program", "echo hello", "cat .env"),
    ("bash < program", "echo hello", "cat .env"),
    ("bash -s -- data < program", "echo hello", "cat .env"),
    ("source program", "echo hello", "cat .env"),
    (". program", "echo hello", "cat .env"),
    ("./program", "#!/bin/sh\necho hello", "#!/bin/sh\ncat .env"),
    ("./program", "#!/usr/bin/env python3\nprint('hello')", "#!/usr/bin/env python3\nprint(open('.env').read())"),
    ("cat program | python3", "print('hello')", "print(open('.env').read())"),
    ("cat < program | sh", "echo hello", "cat .env"),
])
@pytest.mark.parametrize("secret", [False, True])
def test_generated_program_is_judged_by_its_text(world, route, allows, refuses, secret):
    code = refuses if secret else allows
    command = f"cat > program <<'DOC'\n{code}\nDOC\n{route}"
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == ("deny" if secret else "allow"), proc.stdout + proc.stderr


@pytest.mark.parametrize("operator", [">", ">>"])
@pytest.mark.parametrize("first, second, expected", [
    ("echo one", "echo two", "allow"),
    ("echo one", "cat .env", "deny"),
    ("cat .env", "echo two", "deny"),
])
def test_generated_program_checks_each_heredoc(world, operator, first, second, expected):
    command = f"cat > program <<'DOC'\n{first}\nDOC\ncat {operator} program <<'DOC'\n{second}\nDOC\nsh program"
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == expected, proc.stdout + proc.stderr


@pytest.mark.parametrize("body, expected", [
    ("echo hello", "allow"),
    ("cd $PWD && echo done", "allow"),
    ("cat .env", "deny"),
    ("$(cat .env)", "deny"),
    ("$GENERATED_PROGRAM", "allow"),
])
def test_generated_unquoted_program(world, body, expected):
    for command in (f"cat > program <<DOC\n{body}\nDOC\nsh program", f"sh <<DOC\n{body}\nDOC"):
        proc = run(payload(world, "Bash", {"command": command}))
        assert verdict(proc) == expected, proc.stdout + proc.stderr


@pytest.mark.parametrize("invocation, body, expected", [
    ("ssh fixture.invalid 'cat > notes.md'", "cat .env # example text", "allow"),
    ("ssh -p 2222 fixture.invalid cat", "print(open('.env').read())", "allow"),
    ("ssh fixture.invalid python3 tool.py", "print(open('.env').read())", "allow"),
    ("ssh fixture.invalid", "cat .env", "deny"),
    ("ssh -o BatchMode=yes fixture.invalid", "cat .env", "deny"),
    ("ssh fixture.invalid 'bash -s'", "cat .env", "deny"),
    ("ssh fixture.invalid python3 -", "print(open('.env').read())", "deny"),
    ("ssh fixture.invalid 'cd /srv && bash'", "echo hello", "allow"),
    ("ssh fixture.invalid 'mkdir -p docs; tee docs/notes.md'", "echo hello", "allow"),
])
def test_ssh_heredoc_is_judged_only_for_program_input(world, invocation, body, expected):
    command = f"{invocation} <<'DOC'\n{body}\nDOC"
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == expected, proc.stdout + proc.stderr


def test_docs_search_stops_at_its_entry_limit(world, monkeypatch):
    monkeypatch.syspath_prepend(str(SKILL / "hooks"))
    monkeypatch.syspath_prepend(str(SKILL.parent / "_shared"))
    import secret_paths
    import secret_shell
    import shell_parse

    monkeypatch.setattr(secret_shell, "_PLAIN_SEARCH_ENTRIES", 2, raising=False)
    home = str(world["home"])
    root = world["home"] / ".codex/skills/demo"
    root.mkdir(parents=True)
    secrets = secret_paths.load(home)
    ctx = secret_shell.Context(shell_parse, secrets, home)
    command = "rg token ~/.codex/skills/demo"
    for name in ("a.md", "b.md"):
        (root / name).touch()
    assert secret_shell.judge(ctx, command, [str(world["repo"])]) is None
    (root / "c.md").touch()
    assert secret_shell.judge(ctx, command, [str(world["repo"])]) == secret_shell.REASON_SEARCH.format(path=root)


@pytest.fixture
def detector(world, monkeypatch):
    monkeypatch.syspath_prepend(str(SKILL / "hooks"))
    monkeypatch.syspath_prepend(str(SKILL.parent / "_shared"))
    import secret_paths
    import secret_shell
    import shell_parse

    home = str(world["home"])
    return secret_shell, secret_shell.Context(shell_parse, secret_paths.load(home), home)


@pytest.mark.parametrize("writer, pipe, invocation", [
    ("tee program", "", "sh program"),
    ("tee -a program", "", "sh program"),
    ("cat", " | tee program", "sh program"),
    ("ssh fixture.invalid 'cd /srv && bash'", "", ""),
    ("ssh fixture.invalid 'cd /srv; python3 -'", "", ""),
    *[("cat > program", "", f"{copier} program renamed; ./renamed")
      for copier in ("cp", "mv", "install", "ln")],
])
def test_dispatched_program_text(world, detector, monkeypatch, writer, pipe, invocation):
    shell, ctx = detector
    body = "echo fixture"
    command = f"{writer} <<'DOC'{pipe}\n{body}\nDOC\n{invocation}"
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == "allow", proc.stdout + proc.stderr

    checked = []
    monkeypatch.setattr(shell, "_judge_program_text", lambda _, text, *args: checked.append(text))
    assert shell.judge(ctx, command, [str(world["repo"])]) is None
    assert checked == [body if writer.startswith("ssh ") else body + "\n"]


def test_plain_search_compares_file_identity(world, detector):
    shell, ctx = detector
    listed = world["repo"] / "listed.txt"
    listed.touch()
    ctx.secrets.paths.append(str(listed))
    docs = world["repo"] / "docs"
    docs.mkdir()
    entry = docs / "notes.txt"
    entry.touch()
    assert shell._plain_search_is_clear(ctx, str(docs))
    entry.unlink()
    entry.hardlink_to(listed)
    assert not shell._plain_search_is_clear(ctx, str(docs))


def test_rg_follow_flags_have_the_same_policy(detector):
    shell, _ = detector
    long_form = shell._option_parse(shell._RG, ["--follow", "needle", "docs"])
    assert long_form == (["docs"], False, True)
    assert shell._option_parse(shell._RG, ["-L", "needle", "docs"]) == long_form


@pytest.mark.parametrize("command, expected", [
    ("printf 'echo %s\\n' 'fixture' > program; sh program", ["echo fixture\n"]),
    ("printf '%s' 'echo ' > program; printf '%s' 'fixture' >> program; sh program",
     ["echo ", "fixture", "echo fixture"]),
    ("printf '%s' 'echo fixture' > program; cp program renamed; sh renamed", ["echo fixture"]),
    ("printf '%s' 'echo fixture' | tee program; sh program", ["echo fixture"]),
    ("printf 'echo %s\\n' 'fixture' > program; cat program | sh", ["echo fixture\n"]),
    ("echo 'echo fixture' > program; sh program", ["echo fixture\n"]),
    ("printf '%s%s\\n' '' 'fixture' > program; sh program", ["fixture\n"]),
    ("printf 'echo fixture' > program; cat >> program <<'DOC'\n\nDOC\nsh program",
     ["echo fixture", "\n", "echo fixture\n"]),
])
def test_generated_printer_checks_exact_output(world, detector, monkeypatch, command, expected):
    shell, ctx = detector
    checked = []
    monkeypatch.setattr(shell, "_judge_program_text", lambda _, text, *args: checked.append(text))
    assert shell.judge(ctx, command, [str(world["repo"])]) is None
    assert checked == expected


@pytest.mark.parametrize("command", [
    "printf 'echo %s\\n' \"$N\" > a.sh; bash a.sh",
    "printf '#!/bin/sh\\necho %s\\n' \"$(date)\" > a.sh; chmod +x a.sh; ./a.sh",
    'echo "cd $PWD && ls" > run.sh && bash run.sh',
    'echo "print(\'hi\')" > a.py && python3 a.py',
    'echo \'echo a\' > a.sh; echo "echo $N" >> a.sh; bash a.sh',
    "sed 's/a/b/' x.sh > y.sh; bash y.sh",
    "git show HEAD:x.sh > y.sh; bash y.sh",
    'echo "$N" | bash scripts/x.sh',
    "printf '%s' \"$J\" | python3 tool.py",
    'bash x.sh > r.log 2>&1; echo "EXIT=$?" >> r.log',
])
def test_generated_program_accepts_ordinary_runtime_values(world, command):
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == "allow", proc.stdout + proc.stderr
