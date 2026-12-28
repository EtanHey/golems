"""Session folders, round 3 on #1655: JSDoc comment delimiters are not glob roots.

On the M1 the guard refused a release install, `bun <installer>.ts bash
<script> ...`, because the installer's JSDoc comments open with `/**`, and a
bare `/**` read as a glob under `/` that reaches every session folder. Case
(a) is the refused install command verbatim, plus its variants (bare `bun`,
no env prefix, `bun run`, node, deno); the named .ts file is a fixture
carrying the installer's JSDoc comment shapes. Every deny case below is a
real reach that must stay refused. Shell text reaches the hook as JSON on
stdin and never runs.
"""
import sys

import pytest

from test_private_dirs import SKILL, fill, payload, run, verdict, why, world  # noqa: F401 (fixture)

sys.path.insert(0, str(SKILL / "hooks"))
from secret_paths import _parts_reach  # noqa: E402


def bash(world, command, codex=False, cwd=None):
    return run(payload(world, "Bash", {"command": fill(world, command)}, cwd=cwd), codex=codex)


HOSTS = pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])

# The installer's comment shapes: a one-line JSDoc, a JSDoc that runs over
# several lines, a block comment and an empty comment.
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
const half = empty / 2; // don't divide by zero
const version = /^v\\d+\\.\\d+[/*]?$/; /* a regex, then a comment */
const label = `half ${half} of ${empty}`;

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


# (a) The install: an interpreter run of a named script whose text holds JSDoc
#     comments and no session path.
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
def test_a_comment_closer_is_no_glob_from_a_folder_above(installer, codex):
    # `*/` reads as a glob relative to the shell's folder; from ~/.claude that
    # folder holds a session folder.
    proc = bash(installer, "bun {home}/../repo/src/update-gate-installer.ts bash install.sh", codex=codex,
                cwd=installer["home"] / ".claude")
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


@HOSTS
@pytest.mark.parametrize("line", ["let x = 1;/** glued to code, still a comment */",
                                  "/**\n * a JSDoc block\n */"])
def test_a_lexed_block_comments_are_allowed(installer, line, codex):
    (installer["repo"] / "src/update-gate-installer.ts").write_text(INSTALLER + line + "\n")
    proc = bash(installer, "bun src/update-gate-installer.ts bash install.sh", codex=codex)
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


@HOSTS
@pytest.mark.parametrize("value", ["'8'", '"8"', "`8`"])
def test_string_division_before_jsdoc(installer, value, codex):
    script = installer["repo"] / "src/update-gate-installer.ts"
    code = f"const half = {value} / 2;\n/** docs */\n"
    for extra, expected in [("", "allow"), ("const pattern = /unfinished\n", "deny"),
                            ('const files = globSync("/**");\n', "deny")]:
        script.write_text(code + extra)
        proc = bash(installer, "bun src/update-gate-installer.ts bash install.sh", codex=codex)
        assert verdict(proc) == expected, proc.stdout + proc.stderr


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


# zsh GLOB_STAR_SHORT: a leading `**` with a suffix is recursive (round 1, #2).
@HOSTS
@pytest.mark.parametrize("command", ["ls **.jsonl", "print -r -- **.jsonl", "ls ***.jsonl"])
def test_glob_star_short_stays_refused(world, command, codex):
    proc = bash(world, command, codex=codex, cwd=world["home"] / ".codex")
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)


@pytest.mark.parametrize("wanted", [["sessions"], ["archived_sessions"]])
def test_glob_star_short_part_reaches(wanted):
    assert _parts_reach(wanted, ["**.jsonl"], True, True)


# 2. The same characters inside a literal a real glob receives (round 1, #1):
#    Ruby percent literals and word lists, Perl's qw. Not comment delimiters.
RUBY_PERL_GLOBS = [
    "ruby -e 'puts Dir.glob(%q{**/})'",
    "ruby -e 'puts Dir.glob(%q(**/))'",
    "ruby -e 'puts Dir.glob(%w[**/])'",
    "ruby -e 'puts Dir.glob(%Q<**/>)'",
    "ruby -e 'puts Dir.glob(%w[ */ ])'",
    "perl -e 'print for glob(qw( */ ))'",
]


@HOSTS
@pytest.mark.parametrize("command", RUBY_PERL_GLOBS)
def test_ruby_and_perl_literal_globs_stay_refused(world, command, codex):
    proc = bash(world, command, codex=codex, cwd=world["home"] / ".codex")
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)


# The same literals in a named script file: there the code text is the only
# thing judged (an `-e` argument is also judged as a shell word).
NAMED_LITERAL_GLOBS = [
    ("glob.rb", "ruby", "puts Dir.glob(%q{**/})"),
    ("glob.rb", "ruby", "puts Dir.glob(%q(**/))"),
    ("glob.rb", "ruby", "puts Dir.glob(%w[**/])"),
    ("glob.rb", "ruby", "puts Dir.glob(%Q<**/>)"),
    ("glob.rb", "ruby", "puts Dir.glob(%w[ */ ])"),
    ("glob.pl", "perl", "print for glob(qw( */ ));"),
    ("glob.pl", "perl", "print for glob(qw( **/ ));"),
]


@HOSTS
@pytest.mark.parametrize("name,interp,code", NAMED_LITERAL_GLOBS)
def test_named_ruby_and_perl_literal_globs_stay_refused(world, name, interp, code, codex):
    (world["repo"] / name).write_text(code + "\n")
    proc = bash(world, f"{interp} {{home}}/../repo/{name}", codex=codex, cwd=world["home"] / ".codex")
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)


@HOSTS
@pytest.mark.parametrize("line", [
    "const g = globSync(`**/`);",
    "const g = globSync(\"*/\", { cwd: process.cwd() });",
    "const g = globSync('**/', { dot: true });",
])
def test_js_glob_strings_stay_refused(installer, line, codex):
    (installer["repo"] / "src/update-gate-installer.ts").write_text(INSTALLER + line + "\n")
    proc = bash(installer, "bun {home}/../repo/src/update-gate-installer.ts bash install.sh", codex=codex,
                cwd=installer["home"] / ".codex")
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)


# Round 2: a marker inside a JS string, template or regex is no comment. Only a
# block comment's own `/*` and `*/`, as a JS lexer finds them, are skipped.
JS_STRING_MARKERS = [
    "globSync(\" */ \".trim());",
    "globSync(' /** '.trim());",
    "globSync(`\n */\n`.trim());",
    "globSync(String.raw` */ `.trim());",
    "const re = /[ /* ]/;\nglobSync(\" */ \".trim());",
    # The same desync where the text still lexes cleanly after the false
    # comment (the trailing quote pairs with the string's own closing quote).
    "const re = /[ /* ]/;\nglobSync(\" */ \".trim()); // \"",
    "// /** a line comment\nglobSync(\" */ \".trim());",
    "// /* a line comment\nglobSync(\" */ \".trim());",
    "const s = \"\\\" /* \";\nglobSync(\" */ \".trim());",
    # The same with an opener-looking marker in an earlier string of the same
    # kind, so a lexer that ignores strings would pair the two as a comment.
    "const a = \" /* \";\nglobSync(\" */ \".trim());",
    "globSync(' /** '.trim());\n/* a trailing comment */",
    "const t = `\n /*\n`;\nglobSync(`\n */\n`.trim());",
    "const r = String.raw` /* `;\nglobSync(String.raw` */ `.trim());",
]


@HOSTS
@pytest.mark.parametrize("line", JS_STRING_MARKERS)
def test_js_markers_inside_strings_stay_refused(installer, line, codex):
    (installer["repo"] / "src/update-gate-installer.ts").write_text(INSTALLER + line + "\n")
    proc = bash(installer, "bun {home}/../repo/src/update-gate-installer.ts bash install.sh", codex=codex,
                cwd=installer["home"] / ".codex")
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)


# 3. Code that names the folder in a string, inline or in a named script that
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


# 4. A string literal "/**" used as a glob root in code stays refused: inside a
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


# Documented residual: false positives kept, fail-closed. The shared parser
# drops quotes before the guard sees words, so a single-quoted `/**` or
# `** text *` reads as an unquoted glob; and `**` inside a longer part can be
# recursive (zsh GLOB_STAR_SHORT). The fix is quote-aware words in the shared
# parser, a follow-up PR. Comment text in a string literal, a banner opener
# (`/*****`) and a delimiter that does not stand alone are refused the same way.
RESIDUAL = [
    ("printf '/**'", "repo"),
    ("printf '/** Read-only fence. */\\nexport const a = 1;\\n' > jsdoc.ts", "repo"),
    ("printf '** text *'", "above"),  # relative: from a folder above a session folder
    ("echo '/** Read-only fence. */' > jsdoc.ts", "repo"),
    ("python3 -c \"print('/** generated */')\"", "repo"),
    ("node -e \"console.log('/** generated */')\"", "repo"),
    ("node -e \"/** a comment */ console.log(1)\"", "repo"),
]


@HOSTS
@pytest.mark.parametrize("command,where", RESIDUAL)
def test_residual_quoted_comment_text_stays_refused(world, command, where, codex):
    proc = bash(world, command, codex=codex, cwd=world["home"] / ".codex" if where == "above" else None)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)


@HOSTS
@pytest.mark.parametrize("line", ["/******** banner", "/** starred closer **/"])
def test_residual_banner_and_glued_openers_stay_refused(installer, line, codex):
    (installer["repo"] / "src/update-gate-installer.ts").write_text(INSTALLER + line + "\n")
    proc = bash(installer, "bun src/update-gate-installer.ts bash install.sh", codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)


# Fail closed: when the lexer ends inside a string, template, regex or comment,
# nothing in that text is skipped, so the installer's own JSDoc refuses again.
@HOSTS
@pytest.mark.parametrize("line", ["const s = \"unterminated", "const t = `unterminated",
                                  "const r = /unterminated", "/* unterminated"])
def test_unlexable_js_skips_nothing(installer, line, codex):
    (installer["repo"] / "src/update-gate-installer.ts").write_text(INSTALLER + line + "\n")
    proc = bash(installer, "bun src/update-gate-installer.ts bash install.sh", codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)
