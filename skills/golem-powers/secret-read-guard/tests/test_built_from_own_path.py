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
