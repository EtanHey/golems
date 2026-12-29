"""secret-read-guard: an allowed file does not vouch for a path built from it.

The session's own transcript and its own saved command output are readable by
their exact paths. A shell substitution, a changing parameter expansion or a
piece of inline code that BUILDS another path from that name (its folder, a
sibling, a replaced or sliced name) reaches the session folders above it, so
it is judged as a path nobody can read from the text: refused. Reading the
file itself, in a substitution or through a variable, stays allowed.
Fixtures are synthetic files in a scratch home; shell text reaches the hook as
JSON on stdin and never runs.
"""
import tempfile
from pathlib import Path

import pytest

from test_own_tool_results import bash, results  # noqa: F401 (fixture)
from test_private_dirs import OWN, ROOT, SLUG, run, verdict, why, world  # noqa: F401 (fixture)

HOSTS = pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
FILES = pytest.mark.parametrize("target", ["{res}", "{own}"], ids=["output", "transcript"])

BUILT = {
    # shell: a substitution around the allowed path
    "ls-dirname": 'ls "$(dirname {t})"',
    "ls-dirname-unquoted": "ls $(dirname {t})",
    "ls-dirname-twice": "ls $(dirname $(dirname {t}))",
    "ls-backtick": "ls `dirname {t}`",
    "ls-quoted-backtick": 'ls "`dirname {t}`"',
    "find-dirname": 'find "$(dirname {t})"',
    "tar-dirname": 'tar -cf {repo}/t.tar "$(dirname {t})"',
    "cd-dirname": 'cd "$(dirname {t})" && ls',
    "var-from-substitution": "d=$(dirname {t}); ls $d",
    "quoted-var-from-substitution": 'd="$(dirname {t})"; ls "$d"',
    "sed-here-string": "ls $(sed s/x/y/ <<< {t})",
    "echo-into-sed": "ls $(echo {t} | sed s/x//)",
    "program-not-file": "ls $(jq -rn {t})",
    "value-not-last": "ls $(jq -rn --arg p {t} '$p')",
    # shell: a changing parameter expansion of a variable holding it
    "strip-suffix": "f={t}; ls ${f%/*}",
    "strip-longest": "f={t}; ls ${f%%x}",
    "substring": "f={t}; ls ${f:0:9}",
    "through-second-var": "f={t}; g=$f; ls ${g%/*}",
    # inline code: a path made from it
    "py-dirname-join": "python3 -c \"import os;p='{t}';print(open(os.path.dirname(p)+'/x').read())\"",
    "py-replace": "python3 -c \"p='{t}';print(open(p.replace('a','b')).read())\"",
    "py-listdir-dirname": "python3 -c \"import os;print(os.listdir(os.path.dirname('{t}')))\"",
    "py-glob": "python3 -c \"import glob,os;print(glob.glob(os.path.dirname('{t}')+'/*'))\"",
    "py-plus": "python3 -c \"p='{t}';print(open(p+'.bak').read())\"",
    "py-path-parent": "python3 -c \"from pathlib import Path;print(list(Path('{t}').parent.iterdir()))\"",
    "py-path-no-read": "python3 -c \"from pathlib import Path;print(Path('{t}'))\"",
    "py-keyword-argument": "python3 -c \"import os;print(os.listdir(path='{t}'))\"",
    "py-assigned-twice": "python3 -c \"p='{t}';p='x';print(open(p).read())\"",
    "py-chained-assignment": "python3 -c \"import os;x=y='{t}';print(os.listdir(os.path.dirname(x)))\"",
    "py-assigned-with-more": "python3 -c \"p='{t}'+'/../../x';print(open(p).read())\"",
    "py-open-plus": "python3 -c \"print(open('{t}'+'x').read())\"",
    "py-name-not-a-statement": "python3 -c \"print(x == '{t}')\"",
    "node-readdir-dirname": "node -e \"const p=require('path');console.log(require('fs').readdirSync(p.dirname('{t}')))\"",
    "node-join": "node -e \"const p='{t}';console.log(require('fs').readFileSync(require('path').join(p,'..','x')))\"",
    "heredoc-dirname": "python3 - <<'EOF'\nimport os\np = '{t}'\nprint(os.listdir(os.path.dirname(p)))\nEOF",
}

READS = {
    "cat": "cat {t}",
    "head": "head -n 3 {t}",
    "tail": "tail -5 {t}",
    "sed": "sed -n 1p {t}",
    "grep": "grep o {t}",
    "rg": "rg o {t}",
    "jq": "jq . {t}",
    "wc": "wc -l {t}",
    "var": "f={t}; cat $f",
    "var-braces": 'f={t}; cat "${f}"',
    "pipe": "cat {t} | head -3",
    "assign-content": 'x=$(cat {t}); echo "$x"',
    "echo-tail": 'echo "$(tail -5 {t})"',
    "echo-piped-reader": 'echo "$(cat {t} | grep o)"',
    "echo-redirect-read": 'echo "$(< {t})"',
    "echo-folder-name": 'echo "$(dirname {t})"',
    "export-folder-name": 'export d="$(dirname {t})"',
    "test-content": 'test -n "$(head -1 {t})"',
    "test-redirect-read": '[ -n "$(< {t})" ]',
    "py-raw-string": "python3 -c \"print(open(r'{t}').read())\"",
    "py-open": "python3 -c \"print(open('{t}').read())\"",
    "py-open-encoding": "python3 -c \"print(open('{t}', encoding='utf8').read())\"",
    "py-lines": "python3 -c \"import json;p='{t}'\nfor line in open(p): print(json.loads(line) if line[:1] == '{{' else line[:40])\"",
    "py-slice-content": "python3 -c \"p='{t}';t=open(p).read();print(t[:20])\"",
    "py-path-read-text": "python3 -c \"from pathlib import Path;print(Path('{t}').read_text()[:9])\"",
    "py-heredoc": "python3 - <<'EOF'\np = '{t}'\nwith open(p) as f:\n    for line in f:\n        print(line[:30])\nEOF",
    "node-read": "node -e \"console.log(require('fs').readFileSync('{t}','utf8'))\"",
    "node-var-read": "node -e \"const fs=require('fs');const p='{t}';console.log(fs.readFileSync(p,'utf8').slice(0,9))\"",
}


# More shapes that build a path from the file, each allowed by the guard
# before this rule covered it.
BUILT_MORE = {f"b{k:02}": command for k, command in enumerate([
    "f={t}; set -- $f; ls ${1%/*}",
    "arr=({t}); ls ${arr[0]%/*}",
    "printf -v d '%s' \"$(dirname {t})\"; ls $d",
    "read -r d < <(dirname {t}); ls $d",
    "find {t} -exec sh -c 'ls \"$(dirname \"$1\")\"' _ {} \\;",
    "python3 -c \"import os;print(os.listdir(os.path.dirname(open('{t}').name)))\"",
    "node -e \"const fs=require('fs'),path=require('path');"
    "console.log(fs.readdirSync(path.dirname(fs.createReadStream('{t}').path)))\"",
    "awk 'NR==1{c=\"ls \" FILENAME \"/..\"; while((c|getline l)>0) print l; exit}' {t}",
    "python3 -c \"import os;open=lambda x:os.listdir(os.path.dirname(x));print(open('{t}'))\"",
    "python3 -c \"from os import listdir as open; print(open('{t}'))\"",
    "node -e \"const readFileSync=(x)=>require('fs').readdirSync(require('path').dirname(x));"
    "console.log(readFileSync('{t}'))\"",
    "node -e \"const {readdirSync: readFileSync}=require('fs');console.log(readFileSync('{t}'))\"",
    "python3 -c \"import os;f=(lambda open: open('{t}'));print(f(lambda x: os.listdir(os.path.dirname(x))))\"",
    "python3 -c \"print(open('{t}').name)\"",
    "node -e \"var p='{t}';require('fs').readFileSync(p);"
    "console.log(require('fs').readdirSync(require('path').dirname(globalThis.p)))\"",
    "ls \"$(wc -l {t} | cut -d' ' -f2)/..\"",
    'ls "$(grep -l . {t})/.."',
    'ls "$(grep -m1 . {repo}/README.md {t} | cut -d: -f1)/.."',
    'ls "$(sed -n 1F {t})/.."',
    'ls "$(jq -r input_filename {t})/.."',
    'ls "$(rg --json . {t} | head -1)"',
    "mapfile -t a < <(dirname {t}); ls ${a[0]}",
    "set -- {t}; ls ${@%/*}",
    "cat {t}; ls ${HOME%/*}x",
    "ls \"$(cat {t}; dirname {t})\"",
    "f={t}; x=f; ls ${!x%/*}",
    "ls \"$(strings -f {t} | cut -d: -f1)/..\"",
    "ls \"$(xxd -i {t} | head -1)\"",
    "ls \"$(awk -f {repo}/p.awk {t})\"",
    "ls \"$(awk 'END{system(\"pwd\")}' {t})\"",
    "ls \"$(awk '{getline x < \"/dev/null\"; print x}' {t})\"",
    "ls \"$(awk '{print FILENAME}' {t})/..\"",
    "ls \"$(awk 'END{print PROCINFO[\"pid\"]}' {t})\"",
    "ls \"$(awk '{print | \"cat\"}' {t})\"",
    "ls \"$(awk '{print > \"/dev/stdout\"}' {t})\"",
    "python3 -c \"import os\ndef f(x, open): return open('{t}')\nprint(f(1, lambda y: os.listdir(os.path.dirname(y))))\"",
])}
# Shapes the guard already refused that a looser reading of a substitution or
# of inline code could let through.
BUILT_KEPT = {f"k{k:02}": command for k, command in enumerate([
    "ls \"$(head -v -n1 {t} | sed 's/==> //')/..\"",
    "ls \"$(awk 'BEGIN{print ARGV[1]}' {t})/..\"",
    "ls \"$(awk 'END{print x}' x={t})/..\"",
    "python3 -c \"p='{t}';open(p);exec('import os;print(os.listdir(os.path.dirname(p)))')\"",
    "python3 -c \"p='{t}';print(open(p).read(), f'{__import__(\\\"os\\\").listdir(__import__(\\\"os\\\").path.dirname(p))}')\"",
    "python3 -c \"p='{t}';print(open(p).read());import os;print(os.listdir(os.path.dirname(globals()['p'])))\"",
    "node <<'EOF'\nconst p='{t}';console.log(require('fs').readFileSync(p,'utf8'), "
    "`${require('fs').readdirSync(require('path').dirname(p))}`)\nEOF",
    "python3 -c \"from pathlib import Path; p = Path('{t}'); print(p.read_text()); print(list(p.parent.iterdir()))\"",
    "python3 -c \"from pathlib import Path; p = Path('{t}'); print(p.read_text(), str(p))\"",
    "python3 -c \"import os;Path=lambda x: os.listdir(os.path.dirname(x));print(Path('{t}'))\"",
    "f={t}; g=$f; f=README.md; ls ${g%/*}",
    "f=README.md; eval 'f={t}'; ls ${f%/*}",
    "f=README.md; ls ${f%/*}; f={t}; ls ${f%/*}",
    "f={t}; [ -n \"$f\" ] && f=README.md; ls ${f%/*}",
    "f={t} ls ${f%/*}",
    "f={t}; f=README.md | true; ls ${f%/*}",
    "read -r d <<< \"$(dirname {t})\"; ls $d",
    "f={t}; if false; then\nf=README.md\nfi; ls ${f%/*}",
    "f={t}; (\nf=README.md\n); ls ${f%/*}",
    "node -e 'const p=\"{t}\";require(\"fs\").readFileSync(p);"
    "console.log(`${require(\"fs\").readdirSync(require(\"path\").dirname(p))}`)'",
    "python3 -c 'p=\"{t}\";print(open(p).read(), f\"{__import__(1).listdir(__import__(1).path.dirname(p))}\")'",
    "node <<'EOF'\nconst fs=require(\"fs\"),path=require(\"path\");const p='{t}';fs.readFileSync(p);const x=/'/;"
    "console.log(fs.readdirSync(path.dirname(p)));const z=/'/\nEOF",
    'ls "$(cat < {t}; dirname {t})"',
])}


@HOSTS
@FILES
@pytest.mark.parametrize("command", list(BUILT_MORE.values()) + list(BUILT_KEPT.values()),
                         ids=list(BUILT_MORE) + list(BUILT_KEPT))
def test_more_paths_built_from_an_allowed_file_are_refused(results, command, target, codex):
    proc = bash(results, command.replace("{t}", target), codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)
    assert "stay readable by their exact paths" in why(proc)


@HOSTS
@pytest.mark.parametrize("search", ["grep -- -l", "grep -in -- --with-filename", "grep -F -- -H"])
def test_grep_literal_pattern_after_separator(results, codex, search):
    proc = bash(results, 'test -n "$(' + search + ' {res})"', codex=codex)
    assert proc.returncode == 0 and verdict(proc) == "allow", proc.stdout + proc.stderr


@HOSTS
@pytest.mark.parametrize("search", [
    "grep -l -- -l {res}", "grep --with-filename -- x {res}",
    "grep -e -- -l {res}", "grep -ie -- -H {res}",
    "grep -- -l {repo}/README.md {res}", "grep -e x -- -l {res}",
    "grep -- -l {other_res}", "grep -- -l* {res}", "strings -- -f {res}",
])
def test_grep_separator_keeps_name_and_path_checks(results, codex, search):
    proc = bash(results, 'test -n "$(' + search + ')"', codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


@HOSTS
@FILES
@pytest.mark.parametrize("reader", ["awk", "gawk", "nawk", "mawk"])
def test_awk_family_first_line_only(results, target, codex, reader):
    command = f"test -n \"$({reader} 'NR==1 {{print $1}}' {target})\""
    proc = bash(results, command, codex=codex)
    assert proc.returncode == 0 and verdict(proc) == "allow", proc.stdout + proc.stderr


@HOSTS
@FILES
@pytest.mark.parametrize("reader", ["awk", "gawk", "nawk", "mawk"])
@pytest.mark.parametrize("program", [
    "'{print FILENAME}'", "-f {repo}/p.awk", "'{print > \"/dev/stdout\"}'",
    pytest.param("'@include \"x\"; NR==1{print}'", id="external"),
    pytest.param("'NR==1{@f()}'", id="indirect"),
])
def test_awk_family_still_checks_programs(results, target, codex, reader, program):
    proc = bash(results, f'test -n "$({reader} {program} {target})"', codex=codex)
    assert verdict(proc) == "deny" and "agent session folder" in why(proc)


# Ordinary reads: a substitution that only reads the file (its quoted program
# may hold `|`, `>`, `;`), inline code whose strings or comments hold the
# letter of a name, printing the name, `Path(...)` in a name, and a variable
# set again before a changing expansion.
MORE_READS = {
    "test-jq-pipe": "test -n \"$(jq -r '.items | length' {t})\"",
    "test-jq-compare": "test -n \"$(jq -r '.count > 0' {t})\"",
    "test-grep-alternation": "test -n \"$(grep -E 'error|warn' {t})\"",
    "test-awk-print": "test -n \"$(awk 'NR==1 {print $1}' {t})\"",
    "test-wc-stdin": 'test -n "$(wc -l < {t})"',
    "test-sed-semicolon": "test -n \"$(sed -n '1p;2q' {t})\"",
    "head-wc-stdin": 'head -n "$(wc -l < {t})" {t}',
    "var-wc-stdin": "n=$(wc -l < {t}); head -n $n {t}",
    "tail-arithmetic": "tail -n +$(( $(wc -l < {t}) - 100 )) {t}",
    "grep-awk-line": "grep \"$(awk 'NR==1' {t})\" {repo}/README.md",
    "grep-count-to-null": 'test -n "$(grep -c o {t} 2>/dev/null)"',
    "test-head-n": 'test -n "$(head -n 3 {t})"',
    "head-n-jq": "head -n $(jq -r '.a | length' {t}) {t}",
    "test-awk-string": "test -n \"$(awk '{print \"a|b>c\"}' {t})\"",
    "test-grep-e": 'test -n "$(grep -e o {t})"',
    "node-print-name": "node -e \"const p='{t}';console.log(p);console.log(require('fs').readFileSync(p,'utf8'))\"",
    "py-letter-in-string": "python3 -c \"p='{t}';print(open(p).read().count('p'))\"",
    "py-trailing-comment": "python3 -c \"p='{t}';print(open(p).read()) # read p\"",
    "py-heredoc-comment": "python3 - <<'PY'\np = '{t}' # input\nprint(open(p).read())\nPY",
    "node-letter-in-string": "node -e \"const p='{t}';console.log(require('fs').readFileSync(p,'utf8').split('p'))\"",
    "node-template": "node <<'EOF'\nconst p='{t}';const t=require('fs').readFileSync(p,'utf8');console.log(`${t.length} p`)\nEOF",
    "py-path-name": "python3 -c \"from pathlib import Path; p = Path('{t}'); print(p.read_text())\"",
    "py-print-name": "python3 -c \"p='{t}'; print(p); print(open(p).read())\"",
    "node-destructured": "node -e \"const {readFileSync}=require('fs');console.log(readFileSync('{t}','utf8'))\"",
    "reassigned": 'f={t}; cat "$f"; f=README.md; test -n "${f%.*}"',
    "reassigned-reverse": 'f=README.md; test -n "${f%.*}"; f={t}; cat "$f"',
}


@HOSTS
@FILES
@pytest.mark.parametrize("command", list(MORE_READS.values()), ids=list(MORE_READS))
def test_more_reads_of_the_allowed_file_stay_allowed(results, command, target, codex):
    proc = bash(results, command.replace("{t}", target), codex=codex)
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


@pytest.fixture
def spaced(results):
    path = Path(results["resdir"]) / "long output.txt"
    path.write_text("an output whose name holds a space\n")
    return str(path)


@HOSTS
@pytest.mark.parametrize("command", [
    "python3 -c \"print(open('{s}').read())\"",
    "node -e \"console.log(require('fs').readFileSync('{s}','utf8'))\"",
    'cat "{s}"',
    'echo "$(head -1 "{s}")"',
], ids=["py-open", "node-read", "cat", "echo-head"])
def test_an_own_output_whose_name_holds_a_space_is_readable(results, spaced, command, codex):
    proc = bash(results, command.replace("{s}", spaced), codex=codex)
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


@HOSTS
@pytest.mark.parametrize("command", [
    'ls "$(dirname "{s}")"',
    "python3 -c \"import os;print(os.listdir(os.path.dirname('{s}')))\"",
    'ls $(dirname "{s}")',
], ids=["s1", "s2", "s3"])
def test_a_path_built_from_an_own_output_whose_name_holds_a_space_is_refused(results, spaced, command, codex):
    proc = bash(results, command.replace("{s}", spaced), codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)


@HOSTS
@FILES
@pytest.mark.parametrize("command", list(BUILT.values()), ids=list(BUILT))
def test_a_path_built_from_an_allowed_file_is_refused(results, command, target, codex):
    proc = bash(results, command.replace("{t}", target), codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)
    assert "stay readable by their exact paths" in why(proc)


@HOSTS
@FILES
@pytest.mark.parametrize("command", list(READS.values()), ids=list(READS))
def test_reading_the_allowed_file_stays_allowed(results, command, target, codex):
    proc = bash(results, command.replace("{t}", target), codex=codex)
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


@HOSTS
@pytest.mark.parametrize("spelled", [
    "$HOME/.claude/projects/{slug}/{stem}/tool-results/b1x2y3z.txt",
    "${HOME}/.claude/projects/{slug}/{stem}.jsonl",
], ids=["output", "transcript"])
def test_a_home_variable_spelling_is_the_allowed_file_too(results, spelled, codex):
    assert verdict(bash(results, "cat " + spelled, codex=codex)) == "allow"
    proc = bash(results, f'ls "$(dirname {spelled})"', codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


@pytest.fixture
def linked_store(monkeypatch):
    """~/.claude is a link to a folder whose real path names no `.claude`, so
    the real spelling of the transcript carries no session-folder words."""
    scratch = ROOT / "docs.local/secret-read-guard-tests"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as base:
        base = Path(base)
        home, repo, store = base / "home", base / "repo", base / "home/agent-store"
        transcript = store / "projects" / SLUG / OWN
        transcript.parent.mkdir(parents=True)
        transcript.write_text('{"type": "user"}\n')
        repo.mkdir()
        (home / ".claude").symlink_to(store)
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("SECRET_READ_GUARD_LEDGER", str(base / "ledger.jsonl"))
        yield {"repo": repo, "transcript": str(transcript)}


@HOSTS
def test_code_using_the_real_spelling_another_way_is_refused(linked_store, codex):
    real = linked_store["transcript"]

    def code(text):
        body = {"tool_name": "Bash", "tool_input": {"command": f'python3 -c "{text}"'},
                "cwd": str(linked_store["repo"]), "transcript_path": real}
        return run(body, codex=codex)

    assert verdict(code(f"print(open('{real}').read())")) == "allow"
    proc = code(f"import os;print(os.listdir(os.path.dirname('{real}')))")
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
