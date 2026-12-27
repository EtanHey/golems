"""The commands the 1password migration route prints and documents (Codex round 2 on #1682).

`op` is always a stub in a temporary folder that comes first on a PATH without Homebrew, so no test
can reach the real CLI. Every value is invented.
"""
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
SCRIPT = SKILL / "scripts/migrate-env.sh"
WORKFLOW = SKILL / "workflows/migrate-env.md"

OP_STUB = """#!/bin/bash
printf '%s\\n' "$@" >> "$STUB_LOG"
printf -- '--end--\\n' >> "$STUB_LOG"
case "$1" in
  item)
    if [ "$2" = get ]; then
      [ "$3" = "$EXISTING" ] && exit 0
      exit 1
    fi
    exit 0 ;;
  inject)
    [ -n "$INJECT_FAILS" ] && exit 1
    while [ $# -gt 0 ]; do
      if [ "$1" = -o ]; then printf 'db_password: "invented"\\n' > "$2"; fi
      shift
    done ;;
esac
exit 0
"""


@pytest.fixture
def world(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    home = tmp_path / "home dir"
    home.mkdir()
    for name, body in {
        "op": OP_STUB,
        "myapp": '#!/bin/bash\nprintf "%s\\n" "$@" > "$MYAPP_LOG"\n',
    }.items():
        tool = bin_dir / name
        tool.write_text(body)
        tool.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(home),
        "STUB_LOG": str(tmp_path / "op.log"),
        "MYAPP_LOG": str(tmp_path / "myapp.log"),
    }
    return tmp_path, env


def run(args, cwd, env):
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)


def op_calls(env):
    log = Path(env["STUB_LOG"])
    text = log.read_text() if log.exists() else ""
    return [call.splitlines() for call in text.split("--end--\n") if call]


@pytest.mark.parametrize("folder", ["my app", "it's $HOME; echo x"])
def test_printed_command_survives_a_hostile_folder_name(world, folder):
    tmp, env = world
    project = tmp / folder
    project.mkdir()
    source = project / "settings"
    source.write_text("# invented values\nOPENAI_API_KEY=invented-1\nDB_URL=invented 2\nPLAIN=invented-3\n")

    result = run(["bash", str(SCRIPT), str(source), "--project", "demo"], tmp, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "MIGRATION COMPLETE" in result.stdout
    assert re.search(r"Total:\s+\S*3", result.stdout)

    template = Path(f"{source}.template")
    assert template.read_text().splitlines() == [
        "# invented values",
        "OPENAI_API_KEY=op://Private/demo/openai/API_KEY/password",
        "DB_URL=op://Private/demo/db/URL/password",
        "PLAIN=op://Private/demo/misc/PLAIN/password",
    ]

    usage = result.stdout.split("Usage:\n", 1)[1].strip().splitlines()
    assert len(usage) == 1, usage
    Path(env["STUB_LOG"]).unlink()
    pasted = run(["bash", "-c", usage[0]], tmp, env)
    assert pasted.returncode == 0, pasted.stderr
    assert op_calls(env) == [["run", "--env-file", str(template), "--", "npm", "run", "dev"]]


def worked_example():
    blocks = re.findall(r"```bash\n(.*?)```", WORKFLOW.read_text(), re.S)
    found = [block for block in blocks if "op inject" in block and " -o " in block]
    assert len(found) == 1, "one worked example writes a resolved file"
    return found[0]


def test_worked_example_writes_a_private_folder_then_starts_the_tool(world):
    tmp, env = world
    result = run(["bash", "-c", worked_example()], tmp, env)
    assert result.returncode == 0, result.stderr
    folder = Path(env["HOME"]) / ".config/myapp"
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert op_calls(env) == [["inject", "--strict", "-i", "./config.yml.tpl", "-o", str(folder / "config.yml")]]
    assert Path(env["MYAPP_LOG"]).read_text().splitlines() == ["--config", str(folder / "config.yml")]


def test_failed_injection_never_starts_the_tool_on_a_stale_file(world):
    tmp, env = world
    folder = Path(env["HOME"]) / ".config/myapp"
    folder.mkdir(parents=True)
    (folder / "config.yml").write_text("stale\n")
    result = run(["bash", "-c", worked_example()], tmp, {**env, "INJECT_FAILS": "1"})
    assert result.returncode != 0
    assert not Path(env["MYAPP_LOG"]).exists()


@pytest.mark.parametrize("path", [SKILL / "SKILL.md", WORKFLOW], ids=["skill", "workflow"])
def test_op_commands_have_no_angle_placeholder_and_never_source_a_resolved_file(path):
    for block in re.findall(r"```bash\n(.*?)```", path.read_text(), re.S):
        if "op inject" not in block and "op run --env-file \"" not in block:
            continue
        assert not re.search(r"<[a-z]+>", block), block
        assert not re.search(r"(^|[;(&\s])(source|\.)\s+[\"'~$/]", block), block


@pytest.mark.parametrize("answer", ["y\n", "n\n", ""])
def test_confirmation_never_consumes_assignments(world, answer):
    tmp, env = world
    env["EXISTING"] = "demo/misc/FIRST"
    (tmp / "settings").write_text("FIRST=one\nSECOND=two")
    result = subprocess.run(["bash", str(SCRIPT), "settings", "--project", "demo"],
                            cwd=tmp, env=env, input=answer, capture_output=True, text=True)
    assert result.returncode == 0
    assert [row.split("=")[0] for row in (tmp / "settings.template").read_text().splitlines()] == ["FIRST", "SECOND"]
    assert any(call[:2] == ["item", "edit"] for call in op_calls(env)) == (answer == "y\n")


def test_last_existing_item_defaults_to_no_at_eof(world):
    tmp, env = world
    env["EXISTING"] = "demo/misc/LAST"
    (tmp / "settings").write_text("LAST=one\n")
    result = run(["bash", str(SCRIPT), "settings", "--project", "demo"], tmp, env)
    assert result.returncode == 0
    assert "Skipped" in result.stdout
    assert (tmp / "settings.template").read_text().startswith("LAST=op://")


@pytest.mark.parametrize("operation", ["create", "edit"])
def test_failed_write_omits_reference_and_reports_partial_migration(world, operation):
    tmp, env = world
    stub = tmp / "bin/op"
    stub.write_text(OP_STUB.replace('case "$1" in', '''
if [ "$1" = item ]; then
  if [ "$2" = get ] && [ "$FAIL" = edit ] && [ "$3" = demo/misc/FIRST ]; then exit 0; fi
  if [ "$2" = "$FAIL" ] && [ "${!#}" = password=one ]; then exit 1; fi
fi
case "$1" in'''))
    env["FAIL"] = operation
    (tmp / "settings").write_text("FIRST=one\ny\nSECOND=two\n")
    result = subprocess.run(["bash", str(SCRIPT), "settings", "--project", "demo"],
                            cwd=tmp, env=env, input="y\n", capture_output=True, text=True)
    assert result.returncode != 0
    assert "Failed writes: 1" in result.stderr
    assert "MIGRATION COMPLETE" not in result.stdout
    assert (tmp / "settings.template").read_text().splitlines() == ["SECOND=op://Private/demo/misc/SECOND/password"]


@pytest.mark.parametrize("extra", [["--dryrun"], ["another"], ["--project", "--dry-run"], ["--vault", "--dry-run"],
                                   ["--project"], ["--vault"]])
def test_invalid_migration_arguments_stop_before_access(world, extra):
    tmp, env = world
    (tmp / "settings").write_text("FIELD=one\n")
    result = run(["bash", str(SCRIPT), "settings", *extra], tmp, env)
    assert result.returncode == 2 and "Usage:" in result.stderr
    assert not op_calls(env)
    assert not (tmp / "settings.template").exists()


@pytest.mark.parametrize("options", [[], ["--dry-run"]])
def test_colliding_titles_stop_before_any_write(world, options):
    tmp, env = world
    (tmp / "settings").write_text("FIRST=one\nDB_URL=two\nDATABASE_URL=three")
    template = tmp / "settings.template"
    template.write_text("previous\n")
    result = run(["bash", str(SCRIPT), "settings", *options], tmp, env)
    assert result.returncode != 0
    assert "DB_URL" in result.stderr and "DATABASE_URL" in result.stderr
    assert template.read_text() == "previous\n"
    assert not any(call[0] == "item" for call in op_calls(env))


@pytest.mark.parametrize(("literal", "expected"), [
    ('''"'word'"''', "'word'"), ("'inside'", "inside"), ("end'", "end'"),
    ('"start', '"start'), ('"', '"'), ("''", ""),
])
def test_only_one_matching_pair_is_removed(world, literal, expected):
    tmp, env = world
    (tmp / "settings").write_text(f"FIELD={literal}\n")
    result = run(["bash", str(SCRIPT), "settings"], tmp, env)
    assert result.returncode == 0
    assert [call[-1] for call in op_calls(env) if call[:2] == ["item", "create"]] == [f"password={expected}"]


def test_global_examples_match_preview(world):
    tmp, env = world
    examples = re.findall(r"^# ((?:EDITOR|GIT_AUTHOR_EMAIL)=\S+) → (.+)$", WORKFLOW.read_text(), re.M)
    assert len(examples) == 2
    (tmp / "settings").write_text("\n".join(pair for pair, _ in examples))
    result = run(["bash", str(SCRIPT), "settings", "--dry-run"], tmp, env)
    assert result.returncode == 0
    for _, title in examples:
        assert f"op://Private/{title}/password" in result.stdout


@pytest.mark.parametrize("guide", [WORKFLOW, SKILL / "workflows/migrate-mcp.md"])
@pytest.mark.parametrize("code", [0, 1])
def test_resolution_check_is_silent_and_returns_status(world, guide, code):
    tmp, env = world
    section = guide.read_text().split("## Verify Migration\n")[1].split("### Step 2:")[1]
    command = section.split("```bash\n")[1].split("```")[0]
    (tmp / "bin/op").write_text(f"#!/bin/bash\necho example\necho diagnostic >&2\nexit {code}\n")
    result = run(["bash", "-c", command], tmp, env)
    assert result.returncode == code
    assert result.stdout == result.stderr == ""


@pytest.mark.parametrize("existing", ["", "demo/misc/BETA_KEY"])
def test_invalid_utf8_never_shifts_item_titles(world, existing):
    tmp, env = world
    env.update(LC_ALL="en_US.UTF-8", EXISTING=existing)
    (tmp / "settings").write_bytes(b"ALPHA_KEY=caf\xe9\n# next\nBETA_KEY=two\nGAMMA_KEY=three\n")
    result = subprocess.run(["/bin/bash", str(SCRIPT), "settings", "--project", "demo"],
                            cwd=tmp, env=env, input="y\n", capture_output=True, text=True)
    assert result.returncode == 0, result.stderr

    # Some shells accept the first value as bytes. Either way, later writes must stay paired.
    writes = []
    for record in Path(env["STUB_LOG"]).read_bytes().split(b"--end--\n"):
        call = record.splitlines()
        if call[:2] == [b"item", b"create"]:
            writes.append((call[1], call[call.index(b"--title") + 1], call[-1]))
        elif call[:2] == [b"item", b"edit"]:
            writes.append((call[1], call[2], call[-1]))
    expected = [
        (b"edit" if existing else b"create", b"demo/misc/BETA_KEY", b"password=two"),
        (b"create", b"demo/misc/GAMMA_KEY", b"password=three"),
    ]
    rows = (tmp / "settings.template").read_text().splitlines()
    if writes and writes[0] == (b"create", b"demo/misc/ALPHA_KEY", b"password=caf\xe9"):
        expected.insert(0, writes[0])
        assert rows.pop(0) == "ALPHA_KEY=op://Private/demo/misc/ALPHA_KEY/password"
    assert writes == expected
    assert rows == [
        "# next",
        "BETA_KEY=op://Private/demo/misc/BETA_KEY/password",
        "GAMMA_KEY=op://Private/demo/misc/GAMMA_KEY/password",
    ]
