"""Regression cases sent as JSON to the real hook. The shell text never runs."""
import pytest

from test_private_dirs import payload, run, verdict, world  # noqa: F401


@pytest.mark.parametrize("command", [
    "printf '%s\\n' 'Read $DEMO_API_KEY from the environment.' > notes.txt",
    "cat > notes.txt <<'DOC'\nRead $DEMO_API_KEY or $(cat .env) as documented.\nDOC",
    "cat > notes.txt <<'DOC'\nSee ~/notes/<name>.md.\nDOC",
])
def test_literal_data_write(world, command):
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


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
    "cat > notes.txt <<DOC\n$(cat .env)\nDOC",
    "sh <<'DOC'\ncat .env\nDOC",
    "python3 <<'DOC'\nprint(open('.env').read())\nDOC",
    "ssh fixture.invalid <<'DOC'\ncat .env\nDOC",
    "cat > program.sh <<'DOC'\ncat .env\nDOC\nsh program.sh",
    "cat <<'DOC' | python3\nprint(open('.env').read())\nDOC",
    "printf '%s' 'print(open(\".env\").read())' | python3",
    "python3 -c \"print(open('.env').read())\"",
    "python3 -c \"from pathlib import Path; print(list((Path.home() / '.claude' / 'projects').iterdir()))\"",
    "python3 scripts/read-session.py",
    "node --test test/read-fence.test.js",
])
def test_executed_reads_stay_refused(world, command):
    repo = world["repo"]
    (repo / ".env").write_text("DEMO_API_KEY=synthetic-fixture\n")
    (repo / "scripts").mkdir()
    (repo / "scripts/read-session.py").write_text(
        "from pathlib import Path\nprint(list((Path.home() / '.claude' / 'projects').iterdir()))\n"
    )
    (repo / "test").mkdir()
    (repo / "test/read-fence.test.js").write_text(
        "const home = mkdtempSync('/fixture-home-');\n"
        "const sessions = join(home, '.claude', 'projects');\n"
    )
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
