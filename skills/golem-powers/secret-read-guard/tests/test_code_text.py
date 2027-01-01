"""Send synthetic programs to the pre-tool hook, never execute them."""
import sys

import pytest

from test_private_dirs import verdict, why, world  # noqa: F401
from test_python_division import bash


def document(code):
    return "python3 - <<'PY'\n" + code + "\nPY"


PREFIX = "cd samples; /usr/bin/bun report.ts; /usr/bin/scp host:file data; "
TOTAL = """import json
data=json.load(open('data'))
for item in data['items']:
    print(item['count']//10**6)
print(sorted(((round((1.5*r['left']+4*r['right'])/2**30,2),r['label'])
              for r in data['items']),reverse=True)[:3])"""


@pytest.mark.parametrize("command", [
    """python3 -c 'print("  /** title */")'""",
    document("lines = ['/** title */', '/** ', 'end']\nprint(lines)"),
    document("print('é', '/** example */')"),
    document("from pathlib import Path\nPath('out.ts').write_text('/** title */')"),
    document("from pathlib import Path\nPath('out.ts').write_text('''header\n  /**\n   * title\n   */''')"),
    PREFIX + document(TOTAL),
    document(TOTAL),
    pytest.param(PREFIX + document("""print(f"{row['size']/2**20:.2f}")"""),
                 marks=pytest.mark.skipif(sys.version_info < (3, 12), reason="unreliable f-string offsets")),
    *(PREFIX + document(f"print(row['size']{op}10**6)") for op in ("/", "//", " / ", " // ")),
])
def test_text(world, command):
    (world["repo"] / "samples").mkdir()
    proc = bash(world, command)
    assert verdict(proc) == "allow", why(proc)


def test_named_python(world):
    (world["repo"] / "tool.py").write_text("print('/** title */')")
    proc = bash(world, "python3 tool.py")
    assert verdict(proc) == "allow", why(proc)


ROUTES = """option('--paths', 'Examples: "app/*", "app/**/page.tsx", "app/**,!app/[slug]/**", "app/[a]/[b]/**".')"""


@pytest.mark.parametrize("command", ["node tool.js start", "(cd samples && exec node ../tool.js start) &"])
def test_route_pattern_in_a_started_program(world, command):
    (world["repo"] / "samples").mkdir()
    (world["repo"] / "tool.js").write_text(ROUTES)
    proc = bash(world, command)
    assert verdict(proc) == "allow", why(proc)


@pytest.mark.parametrize("pattern", [
    "/**", "{home}/.claude/[p]rojects/**", "{home}/.claude/project[s]/**", "{base}/hom[e]/**", "{base}/[a-z]/../**",
    "../hom[e]/**", "../[x]/../home/.claude/**", "$x[0]/**", "${x[0]}/**", "]/**", "a]/**", "+[x]/**", "[x]/**",
    "/.claud[e]/**", "/project[s]/**", ".claud[e]/**", "a/.claud[e]/**", "a/../hom[e]/**", "a[b]/../**",
    "*[s]/**", "**/[x]/**", "project[s]/**", "projects/[x]/**", "sessions/a/[x]/**",
])
def test_bracket_pattern_near_sessions_stays_refused(world, pattern):
    for name in ("home", "base"):
        pattern = pattern.replace("{" + name + "}", str(world[name]))
    (world["repo"] / "tool.js").write_text(f"glob(`{pattern}`)")
    assert verdict(bash(world, "node tool.js")) == "deny"


INLINE = """python3 -c 'print("/** title */")'"""
DOC = document("print('/** title */')")
SCRIPT = "python3 tool.py"


def write_then(name, command):
    return document(f"from pathlib import Path\nPath('{name}').write_text('/** title */')") + "\n" + command


# Only the shell flow matters here. Keep the generated files inert.
FLOWS = {
    "xargs": INLINE + " | xargs ls -R",
    "pipe": DOC.replace("'PY'", "'PY' | bash"),
    "redirect-run": DOC.replace("'PY'", "'PY' > x.sh; bash x.sh"),
    "write-shell": write_then("x.sh", "bash x.sh"),
    "prefix-write": PREFIX + write_then("x.sh", "bash x.sh"),
    "write-python": write_then("x.py", "python3 x.py"),
    "write-node": write_then("x.js", "node x.js"),
    "read-loop": INLINE + " | while read a b; do ls -R $a; done",
    "write-xargs": write_then("x.txt", "xargs ls -R < x.txt"),
    "prefix": PREFIX + DOC,
    "redirect": DOC.replace("'PY'", "'PY' > out"),
    "background": INLINE + " &",
    "conditional": INLINE + " && true",
    "newline": INLINE + "\ntrue",
    "quoted-separator": INLINE + "; ';'",
    "trap": "trap true EXIT; " + INLINE,
    "capture": "result=$(" + INLINE + ")",
    "if": "if " + INLINE + "; then true; fi",
    "while": "while " + INLINE + "; do break; done",
    "function": "show() { " + INLINE + "; }",
    **{form + "-" + label: command + suffix
       for form, command in (("inline", INLINE), ("script", SCRIPT))
       for label, suffix in (("stderr", " |& cat"), ("tee", " | tee out"),
                             ("process", " > >(cat)"), ("append", " >> out"))},
}


@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("case", FLOWS)
def test_output_flow(world, case, codex):
    (world["repo"] / "samples").mkdir()
    (world["repo"] / "tool.py").write_text("print('/** title */')")
    proc = bash(world, FLOWS[case], codex=codex)
    assert verdict(proc) == "deny", proc.stdout
    assert "agent session folder" in why(proc), why(proc)


@pytest.mark.parametrize("command", [INLINE, DOC, SCRIPT])
def test_doc_after_cd(world, command):
    (world["repo"] / "samples").mkdir()
    (world["repo"] / "samples/tool.py").write_text("print('/** title */')")
    proc = bash(world, "cd samples && " + command)
    assert verdict(proc) == "allow", why(proc)


@pytest.mark.parametrize("extra", ["", "function match(x: string) { return /'/g.test(x) }"])
def test_named_typescript(world, extra):
    for name in ("one.ts", "two.ts"):
        (world["repo"] / name).write_text("/** title */\n" + extra)
    proc = bash(world, 'bash setup.sh; echo "$?"; bun one.ts --nope; echo "$?"; bun two.ts; echo "$?"')
    assert verdict(proc) == "allow", why(proc)


@pytest.mark.parametrize("command", [
    *(document("s='/** title */'\n" + call) for call in (
        "glob.glob(s)", "os.walk(s)", "os.listdir(s)", "Path('.').glob(s)", "open(s)",
        "subprocess.run([s])", "open(''.join([s]))", "open(f'{s}')", "exec(s)", "fn(s)")),
    *(f"""node -e 'const s="/** title */"; {call}'""" for call in (
        "fs.glob(s)", "fs.readdirSync(s)", "fs.opendir(s)", "fs.open(s)", "exec(s)",
        'fs.open([s].join(""))', "fs.open(`${s}`)")),
    document("print('/** title */'"),
    document("print('/** {other} */')"),
    document("print('prefix /** title */')"),
    document("print('/**/more')"),
    document("print('/** title */'); open('/** title */')"),
    document("open('/** title */','w').write('text')"),
    document("print('/** title */'); print('/**')"),
    document("print('/** title */'); open('other')"),
    document("print = open\nprint('/** title */')"),
    document("from pathlib import Path\nPath('/** title */').write_text('hello')"),
    document("import subprocess as other\nprint('/** title */')"),
    document("print('/** title ' '*/')"),
    document("print('/** title */', file=out)"),
    document("print('/** title */'); other = fn()"),
    document("obj.title = '/** title */'"),
    document("print('/** title */'); fn = print; fn(s)"),
    document("print('/** title */'); print('/**more')"),
    document("# coding: latin-1\nprint('/** title */')"),
    "python3 - <<PY\nprint('/** title */')\nPY",
    "cd samples; /usr/bin/bun report.ts; python3 -c 'print((4)/2**3)'",
    "cd samples; /usr/bin/bun $OPT; " + document(TOTAL),
    "cd samples; bun report.ts; " + document(TOTAL),
    "cd samples; /usr/bin/bun report.ts | " + document(TOTAL),
    "cd samples; /usr/bin/bun report.ts; " + document(TOTAL).replace("<<", "3<<"),
    "cd $DIR; /usr/bin/bun report.ts; " + document(TOTAL),
    "node -e '/** {other} */'",
    PREFIX + document("print(row['size']//10**6"),
    PREFIX + document("print((Path('/'))/2**3)"),
    PREFIX + document("print((4)/2**3)").replace("'PY'", "PY"),
    "python3 missing.py /**",
])
def test_still_private(world, command):
    proc = bash(world, command)
    assert verdict(proc) == "deny", proc.stdout
    assert "agent session folder" in why(proc), why(proc)
