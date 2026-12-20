"""Session folders, round 3 on #1655: comment delimiters are not glob roots.

On the M1 the guard refused a release install, `bun <installer>.ts bash
<script> ...`, because the installer's JSDoc comments open with `/**`, and a
bare `/**` read as a glob under `/` that reaches every session folder. The
same message refused `printf '/** Read-only fence. */\\n...' > jsdoc.ts`,
where `/**` is one segment of a single-quoted data argument. Every deny case
below is a real reach that must stay refused; every allow case is one of
those false positives. Shell text reaches the hook as JSON on stdin and never
runs. Case (a) is the refused install command verbatim, plus its variants
(bare `bun`, no env prefix, node, deno); the named .ts file is a fixture
carrying the installer's JSDoc comment shapes.
"""
import pytest

from test_private_dirs import fill, payload, run, verdict, why, world  # noqa: F401 (fixture)


def bash(world, command, codex=False, cwd=None):
    return run(payload(world, "Bash", {"command": fill(world, command)}, cwd=cwd), codex=codex)


HOSTS = pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])

# The installer's comment shapes: a one-line JSDoc, a JSDoc that runs over
# several lines, a block comment, an empty comment and a starred closer.
INSTALLER = """\
import { spawnSync } from "node:child_process";

/** Read-only identity fence shared by postflight and its internal startup helper. */
export function fence(path: string): string {
  return path;
}

/** Availability backstop, never installer authorization. No rollback or half-state repair.
 * The running target replaces the unavailable old controller's exit receipt. */
export function backstop(): void {}

/* plain block comment */
const empty = 1; /**/

/***************
 * banner
 ***************/
const [shell, script, ...rest] = process.argv.slice(2);
spawnSync(shell, [script, ...rest], { stdio: "inherit" });
"""

INSTALL_SH = "#!/bin/sh\necho installing VoiceBar 2.4.20\n"

# The VoiceBar 2.4.20 install the M1 refused, word for word from the lead's
# record (refused-command-2.4.20.txt line 15).
REFUSED = ("VOICELAYER_UPDATE_TARGET_SHA=cf860e1553bbcaa9cb92f6fbad6d98e6512d75e6 /opt/homebrew/bin/bun "
           "src/update-gate-installer.ts bash \"$PWD/docs.local/2.4.20/install-candidate-2420.sh\" > "
           "docs.local/2.4.20/install.log 2>&1; echo \"exit=$?\"; cat docs.local/2.4.20/install.log | cut -c1-400")


@pytest.fixture
def installer(world):
    repo = world["repo"]
    (repo / "src").mkdir()
    (repo / "src/update-gate-installer.ts").write_text(INSTALLER)
    (repo / "install.sh").write_text(INSTALL_SH)
    (repo / "docs.local/2.4.20").mkdir(parents=True)
    (repo / "docs.local/2.4.20/install-candidate-2420.sh").write_text(INSTALL_SH)
    return world


# (a) The install shape: an interpreter run of a named script whose text holds
#     JSDoc comments and no session path.
INSTALL_RUNS = [
    # The refused command, verbatim (it names no home or worktree path; the
    # shell's folder, the fixture repo, stands in for the M1 worktree).
    REFUSED,
    "VOICELAYER_UPDATE_TARGET_SHA=cf860e1553bbcaa9cb92f6fbad6d98e6512d75e6 bun src/update-gate-installer.ts bash"
    " \"$PWD/docs.local/2.4.20/install-candidate-2420.sh\"",
    "/opt/homebrew/bin/bun src/update-gate-installer.ts bash docs.local/2.4.20/install-candidate-2420.sh",
    "bun src/update-gate-installer.ts bash install.sh --version 2.4.20",
    "bun src/update-gate-installer.ts bash install.sh --version 2.4.20 > docs.local/2.4.20/install.log 2>&1;"
    " cat docs.local/2.4.20/install.log",
    "bun run src/update-gate-installer.ts bash install.sh",
    "node src/update-gate-installer.ts bash install.sh",
    "deno run --allow-run src/update-gate-installer.ts bash install.sh",
]


@HOSTS
@pytest.mark.parametrize("command", INSTALL_RUNS)
def test_a_jsdoc_script_run_is_allowed(installer, command, codex):
    proc = bash(installer, command, codex=codex)
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


@HOSTS
def test_a_starred_closer_is_no_glob_from_a_folder_above(installer, codex):
    # `*/` and `**/` read as globs relative to the shell's folder; from
    # ~/.claude that folder holds a session folder.
    proc = bash(installer, "bun {home}/../repo/src/update-gate-installer.ts bash install.sh", codex=codex,
                cwd=installer["home"] / ".claude")
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


# (b) A single-quoted printf argument is data: its `/**` never expands.
PRINTF_DATA = [
    "printf '/** Read-only fence. */\\nexport const a = 1;\\n' > jsdoc.ts",
    "printf '/** Read-only fence. */\\n'",
    "echo '/** Read-only fence. */' > jsdoc.ts",
]


@HOSTS
@pytest.mark.parametrize("command", PRINTF_DATA)
def test_b_quoted_comment_text_is_allowed(world, command, codex):
    proc = bash(world, command, codex=codex)
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


# The same comment text as a string literal in inline code (a generator
# writing a header) is data too: `**` inside a longer name is one `*`.
CODE_DATA = [
    "python3 -c \"print('/** generated */')\"",
    "node -e \"console.log('/** generated */')\"",
    "node -e \"/** a comment */ console.log(1)\"",
]


@HOSTS
@pytest.mark.parametrize("command", CODE_DATA)
def test_b_comment_text_in_inline_code_is_allowed(world, command, codex):
    proc = bash(world, command, codex=codex)
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


# Real reaches stay refused.
# 1. An unquoted shell glob that reaches the folders.
SHELL_GLOBS = [
    "ls /**/projects",
    "cat ~/.claude/**",
    "ls /**",
    "printf '%s\\n' /**",
    "ls ~/.claude/proj**",
    "ls ~/.cl**/*",
    "ls {home}/**/{slug}",
]


@HOSTS
@pytest.mark.parametrize("command", SHELL_GLOBS)
def test_unquoted_shell_globs_stay_refused(world, command, codex):
    proc = bash(world, command, codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)


# 2. Code that names the folder in a string, inline or in a named script that
#    also holds JSDoc comments.
CODE_REACHES = [
    "python3 -c \"open('{home}/.claude/projects/a.jsonl')\"",
    "python3 -c \"import glob; glob.glob('{home}/.claude/projects/**')\"",
    "node -e \"/** reads */ require('fs').readdirSync('{home}/.claude/projects')\"",
    # A bare glob token that only starts like a comment opener (Perl's <...>).
    "perl -e \"print for </**/projects/*>\"",
]


@HOSTS
@pytest.mark.parametrize("command", CODE_REACHES)
def test_code_naming_the_folder_stays_refused(world, command, codex):
    proc = bash(world, command, codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)


@HOSTS
@pytest.mark.parametrize("line", [
    "const p = \"{home}/.claude/projects/a.jsonl\";",
    "const p = `${process.env.HOME}/.claude/projects`;",
    "/** reads ~/.claude/projects */",
])
def test_jsdoc_script_naming_the_folder_stays_refused(installer, line, codex):
    (installer["repo"] / "src/update-gate-installer.ts").write_text(INSTALLER + fill(installer, line) + "\n")
    proc = bash(installer, "bun src/update-gate-installer.ts bash install.sh", codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)


# 3. A string literal "/**" used as a glob root in code stays refused: inside a
#    string it is a pattern an API can expand (Python's recursive glob walks
#    every folder under `/`), not a comment delimiter.
@HOSTS
@pytest.mark.parametrize("command", [
    "python3 -c \"import glob; glob.glob('/**', recursive=True)\"",
    "python3 -c \"import glob; glob.glob('/**/projects/*', recursive=True)\"",
    "ruby -e \"Dir.glob('/**/*')\"",
])
def test_string_literal_glob_root_stays_refused(world, command, codex):
    proc = bash(world, command, codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)


@HOSTS
def test_jsdoc_script_with_a_string_glob_root_stays_refused(installer, codex):
    (installer["repo"] / "src/update-gate-installer.ts").write_text(
        INSTALLER + "import { globSync } from \"glob\";\nglobSync(\"/**\", { dot: true });\n")
    proc = bash(installer, "bun src/update-gate-installer.ts bash install.sh", codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)
