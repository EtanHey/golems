"""Division in inline Python is not a path; a path built with `/` still is.

`print((a+b)/2**10)`: the closing parenthesis splits the expression, so the rest
(`/2**10`) used to read as a glob from the filesystem root that reaches a session
folder. The guard now parses the code and asks what each `/` divides.
Shell text reaches the hook as JSON on stdin and never runs.
"""
import sys

import pytest

from test_private_dirs import SKILL, fill, payload, run, verdict, why, world  # noqa: F401 (fixture)

sys.path.insert(0, str(SKILL / "hooks"))
from python_division import division_offsets  # noqa: E402


def bash(world, command, codex=False, cwd=None):
    return run(payload(world, "Bash", {"command": fill(world, command)}, cwd=cwd), codex=codex)


ARITHMETIC = [
    "python3 -c 'print((a+b)/2**1)'",
    "python3 -c 'x=5; print((x)/1024**3)'",
    "python3 -c 'layers=6; samples=960; print((samples)/2**layers)'",
    "python3 -c 'n=3; print((7+n)//n**2)'",
    pytest.param("python3 -c 'print(f\"{(7+1)/2**3:.2f}\")'", marks=pytest.mark.skipif(
        sys.version_info < (3, 12), reason="older parsers misplace code inside an f-string, so it stays refused")),
    "python3 -c 'import os; print(os.path.getsize(\"tool.py\")/1024**2)'",
    "python3 -c 'from pathlib import Path; print((Path(\"tool.py\").stat().st_size)/1024**2)'",
    "python3 -c 'rows=[1,2]; print(sum(rows)/len(rows)**2, [r for r in rows][0]/2**4)'",
    "python3 -c 'é=\"é\"; n=4; print(é, (n)/2**3)'",
    "python3 - <<'PY'\ntotal = 12\nprint((total)\n      /2**3)\nPY",
    "python3 <<< 'print((4)/2**3)'",
]


@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("command", ARITHMETIC)
def test_number_division_is_allowed(world, command, codex):
    proc = bash(world, command, codex)
    assert verdict(proc) == "allow", why(proc)
    assert proc.stderr == ""


# Each is refused before and after: a string, a pathlib value, code that does
# not parse, text outside the parsed code, or a real folder beside a division.
STAYS_REFUSED = [
    "python3 -c 'from pathlib import Path; print(list((Path.home()/\".claude\"/\"projects\").iterdir()))'",
    "python3 -c 'from pathlib import Path; print((Path(\"/\"))/x**1)'",
    "python3 -c 'from pathlib import Path as P; p=P(\"/\"); print((p)/2**3)'",
    "python3 -c 'from pathlib import Path; q=Path.home(); r=q; print((r)/2**3)'",
    "python3 -c 'import pathlib; print((pathlib.Path.home().parent)/2**3)'",
    "python3 -c 'print((\"a\"+b)/2**3)'",
    "python3 -c 'print((f\"{a}\")/2**3)'",
    "python3 -c 'for p in [\"/\"]: print((p)/2**3)'",
    "python3 -c 'root=lambda: \"/\"; print((root())/2**3)'",
    "python3 -c 'def root():\n return str(1)\nprint((root())/2**3)'",
    "python3 -c 'class P(str):\n def __truediv__(s, o): return s\nprint((P())/2**3)'",
    "python3 -c 'print((a+b)/2**3'",
    "python3 -c 'print \"x\"; print((a+b)/2**3)'",
    "python3 -c 'print((a+b)/2**3)' /**",
    "python3 -c 'print((a+b)/2, open(\"{other}\").read())'",
    "python3 -c 'print((a+b)/2**3) # /**'",
    "python3 -c 'print((a+b)/2**3, \"/**\")'",
    "python3 -c 'print((a+b)/2**3); import os; print(os.listdir(\"{home}/.codex/sessions\"))'",
    "node -e 'console.log((a+b)/2**3)'",
    "ls (a+b)/2**3 /**",
    "ls /2**3",
]


@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("command", STAYS_REFUSED)
def test_neighbours_stay_refused(world, command, codex):
    assert verdict(bash(world, command, codex)) == "deny"


def test_a_secret_path_built_with_a_slash_stays_refused(world):
    (world["home"] / ".codex/auth.json").write_text("{}")
    for command in [
        "python3 -c 'from pathlib import Path; print((Path.home()/\".codex\"/\"auth.json\").read_text(), (6)/2**3)'",
        "python3 -c 'print((6)/2**3, open(\"{home}/.codex/auth.json\").read())'",
        "python3 -c 'from pathlib import Path; f=\"a\"+\"b\"; print((6)/2**3, (Path.home()/f).read_text())'",
        "python3 -c 'from pathlib import Path; print((6)/2**3, list(Path.home().joinpath(\".codex\").iterdir()))'",
        "python3 -c 'import os; h=os.path.expanduser(\"~\"); print((6)/2**3, open(h+\"/.codex/\"+\"auth.json\").read())'",
        "cd ~/.claude && python3 -c 'import os; print((6)/2**3, os.listdir(\"projects\"))'",
    ]:
        assert verdict(bash(world, command)) == "deny", command


@pytest.mark.parametrize("code,slashes", [
    ("(a+b)/2", 1), ("(a)//2", 2), ("a/b", 0), ("(a)/b/2", 2), ("2/(a)", 1), ("a/'x'", 0),
    ("def f(p):\n return (p)/2\nf('/')", 0), ("(a)/2\nPath(b)/c", 0), ("x.append('a')\n(x[0])/2", 0),
    ("p='x'\nq=p\n(q)/2", 0), ("(a # /\n)/ 2", 1), ("x=x\ny=[x,'s']\n(y[0])/2", 0),
    ("(a", 0), ("a\0/2", 0), ("(" * 5000 + "a" + ")" * 5000 + "/2", 0),
])
def test_which_slashes_divide_numbers(code, slashes):
    found = division_offsets(code)
    assert len(found) == slashes and all(code[i] == "/" for i in found)
