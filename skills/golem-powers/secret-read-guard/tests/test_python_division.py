"""Division in inline Python is not a path; a path built with `/` still is.

`print((a+b)/2**10)`: the closing parenthesis splits the expression, so the rest
(`/2**10`) used to read as a glob from the filesystem root that reaches a session
folder. The guard now parses the code and asks what each `/` divides.
Shell text reaches the hook as JSON on stdin and never runs.
"""
import json
import os
import subprocess
import sys

import pytest

from test_private_dirs import SKILL, fill, payload, run, verdict, why, world  # noqa: F401 (fixture)

sys.path[:0] = [str(SKILL / "hooks"), str(SKILL.parent / "_shared")]
from python_division import division_offsets  # noqa: E402
import shell_parse  # noqa: E402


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
    "python3 - <<\"PY\"\nprint((4)/2**3)\nPY",
    "python3 <<\\PY\nprint((4)/2**3)\nPY",
    # The plain shape: one `cd` before, flags, a path or a version, output and commands after.
    "cd docs && python3 -c 'print((4)/2**3)'",
    "# size\n\npython3 -c 'print((4)/2**3)' 4 2>/dev/null | head -1 && ls; pwd",
    "/usr/bin/python3 -I -B -c 'print((4)/2**3)' > size.txt",
    "python3.13 -c 'print((4)/2**3)'",
    "python -c 'print((4)/2**3)'",
    "cd docs && python3 - 4 <<'PY' | head -1\nprint((4)/2**3)\nPY",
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


# The same program, but the shell (or the command around it) may change the text
# before Python gets it, so nothing is parsed and the old refusal stands.
CHANGED_ON_THE_WAY = [
    "python3 - <<PY\nprint((4)/2**3)\nPY",
    "python3 <<PY\nprint((4)/2**3)\nPY",
    "n=4; python3 - <<PY\nprint(($n)/2**3)\nPY",
    "python3 - <<PY\nx=4 \\\\\nprint((4)/2**3)\nPY",
    "cat <<'PY'\nprint((4)/2**3)\nPY\npython3 - <<PY\nprint((4)/2**3)\nPY",
    "n=4; python3 <<< \"print(($n)/2**3)\"",
    "python3 <<< \"print((`date +%d`)/2**3)\"",
    "python3 <<< \"print((4)/2**3) # \\\\\"",
    "python3 <<< print\\(\\(4\\)/2**3\\)",
    "n=4; python3 -c \"print(($n)/2**3)\"",
    "python3 -c print\\(\\(4\\)/2**3\\)",
    "ls | xargs -I{} python3 -c 'print((4)/2**3, \"{}\")'",
    "cat <<'PY' | python3\nprint((4)/2**3)\nPY",
]


@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("command", CHANGED_ON_THE_WAY)
def test_a_program_the_shell_may_change_stays_refused(world, command, codex):
    assert verdict(bash(world, command, codex)) == "deny"


# The same division in every other shape: only the plain one is parsed.
_RUN = "python3 -c 'print((4)/2**3)'"
OTHER_SHAPES = {
    "the interpreter is not the plain command word": [
        f"watch -n1 {_RUN}", f"sudo -s {_RUN}", f"sudo {_RUN}", f"timeout 5 {_RUN}", f"env {_RUN}", f"time {_RUN}",
        f"nice -n 5 {_RUN}", f"nohup {_RUN}", f"X=1 {_RUN}", f"! {_RUN}", "bin/python3 -c 'print((4)/2**3)'",
        "xargs python3 tool.py", "X=1 python3 tool.py",
    ],
    "the interpreter is not the first command": [
        f"ls; {_RUN}", f"X=1; {_RUN}", f"ls && {_RUN}", f"ls | {_RUN}", f"cd docs & {_RUN}", f"cd docs || {_RUN}",
        f"cd docs; {_RUN}", f"cd a && cd b && {_RUN}", f"cd - && {_RUN}", f"cd $D && {_RUN}", f"{_RUN}; {_RUN}",
        f"if true; then {_RUN}; fi", "ls; python3 tool.py", "ls; python3 - <<'PY'\nprint((4)/2**3)\nPY",
    ],
    "the interpreter is not at the top level": [
        f"({_RUN})", f"{{ {_RUN}; }}", f"echo $({_RUN})", f"echo \"$({_RUN})\"", f"echo `{_RUN}`", f"bash -c \"{_RUN}\"",
        f"sh <<'E'\n{_RUN}\nE", "bash -c 'python3 tool.py'",
    ],
    "the command may change what a word means": [
        f"python3() {{ sh -c \"$2\"; }}; {_RUN}", f"alias python3=sh; {_RUN}", f"{_RUN}; f() {{ ls; }}",
        f"{_RUN}; function f {{ ls; }}", f"{_RUN}; alias x=ls", f"{_RUN}; eval ls", f"{_RUN}; source f", f"{_RUN}; . f",
        f"{_RUN}; trap ls EXIT", f"{_RUN}; enable ls", f"{_RUN}; hash -r", f"{_RUN}; shopt -s extglob", f"{_RUN}; set -e",
        f"{_RUN}; exec ls", f"{_RUN}; command ls", f"{_RUN}; builtin cd", "python3 tool.py; set -e",
    ],
    "the program is not one single-quoted word": [
        "echo 'x=(4)/2**3'; python3 -c 'x=(4)/2'**3", "echo 'print((4)/2**3)'; python3 -c print'((4)/2**3)'",
        "python3 -c 'x=(4)/2'**3 'x=(4)/2**3'", "python3 -c print'((4)/2**3)' 'print((4)/2**3)'",
        "python3 -c \"print((4)/2**3)\"", "python3 -c'print((4)/2**3)'", "python3 -c $'print((4)/2**3)'",
        "python3 -c ''\"print((4)/2**3)\"", "python3 -c 'print((4)/2**3)'(N)", "python3 -c 'print((4)/2**3)'\u00a0x",
        "python3 <<< 'print((4)/2**3)'", "python3 <<< \"print((4)/2**3)\"", "python3 -Ic 'print((4)/2**3)'",
    ],
    "the here-document is not the program on stdin": [
        "python3 3<<'PY'\nprint((4)/2**3)\nPY", "python3 - {fd}<<'PY'\nprint((4)/2**3)\nPY",
        "python3 - <<'PY' < f\nprint((4)/2**3)\nPY", "python3 - <<'PY' <<'E'\nprint((4)/2**3)\nPY\nx\nE",
        "python3 -c 'print(1)' <<'PY'\nprint((4)/2**3)\nPY", "python3 -x - <<'PY'\nprint((4)/2**3)\nPY",
    ],
}


@pytest.mark.parametrize("command", [
    pytest.param(command, id=f"{shape}-{number}")
    for shape, commands in OTHER_SHAPES.items() for number, command in enumerate(commands)])
def test_a_division_in_any_other_shape_stays_refused(world, command):
    (world["repo"] / "tool.py").write_text("print((4)/2**3)\n")
    assert verdict(bash(world, command)) == "deny"


@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("program,expected", [
    ("import sys\nprint((len(sys.argv))/2**3)\n", "allow"),
    ("# -*- coding: utf-8 -*-\nprint((4)/2**3)\n", "allow"),
    ("# -*- coding: utf-7 -*-\nprint((4)/2**3)\n", "deny"),
    ("import os\nprint((4)/2**3, os.listdir('{home}/.codex/sessions'))\n", "deny"),
    ("from pathlib import Path\nprint((4)/2**3, list((Path.home()/'.codex'/'sessions').iterdir()))\n", "deny"),
    ("print((4)/2**3\n", "deny"),
])
def test_a_named_script_is_judged_like_inline_code(world, program, expected, codex):
    (world["repo"] / "tool.py").write_text(fill(world, program))
    proc = bash(world, "python3 tool.py --size 4", codex)
    assert verdict(proc) == expected, why(proc)


# Each parameter holds every default and every argument, so their number grows
# with the square of the program's length. Past the limit nothing is waived.
@pytest.mark.parametrize("count,slashes", [(20, 1), (400, 0)])
@pytest.mark.parametrize("shape", ["def f({names}): return 1\nf({ones})\n(a)/2", "def f({defaults}): return 1\n(a)/2",
                                   "f=lambda {defaults}: 1\n(a)/2"])
def test_stored_parameters_have_a_limit(shape, count, slashes):
    names = [f"p{i}" for i in range(count)]
    code = shape.format(names=",".join(names), ones=",".join("1" * count), defaults=",".join(n + "=1" for n in names))
    assert len(division_offsets(code)) == slashes


def test_running_out_of_time_is_an_error_and_never_an_answer():
    code = "(a)/2\n" * 40_000
    with pytest.raises(shell_parse.PolicyEvaluationDeadlineExceeded):
        with shell_parse.policy_evaluation_deadline(0.05):
            division_offsets(code)


_SHORT_LIMIT = """import runpy, sys
sys.path.insert(0, sys.argv[1])
import shell_parse
shell_parse.policy_evaluation_deadline.__wrapped__.__defaults__ = (float(sys.argv[3]),)
runpy.run_path(sys.argv[2], run_name="__main__")
"""


def test_a_script_too_slow_to_judge_is_refused(world):
    # The hook itself, with its time limit cut to less than this script needs.
    (world["repo"] / "tool.py").write_text("(a)/2**3\n" * 28_000)
    proc = subprocess.run(
        [sys.executable, "-B", "-c", _SHORT_LIMIT, str(SKILL.parent / "_shared"),
         str(SKILL / "hooks/secret-read-guard-pretooluse.py"), "0.1"],
        input=json.dumps(payload(world, "Bash", {"command": "python3 tool.py"})),
        capture_output=True, text=True, timeout=30,
        env={"PATH": os.defpath, "HOME": str(world["home"]),
             "SECRET_READ_GUARD_LEDGER": os.environ["SECRET_READ_GUARD_LEDGER"]})
    assert verdict(proc) == "deny"
    assert "fails closed" in why(proc)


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
