"""The command cases the guards' own test files hold, for guard-helper parity runs.

A case is every string literal a guard test passes as a Bash command: the value of a
"command" key or a command= keyword, and every string in a pytest.mark.parametrize
list in those files. Read from the test sources with ast; nothing is run.
"""

import ast
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TEST_DIRS = (
    "skills/golem-powers/git-guardian/hooks/tests",
    "skills/golem-powers/tmp-block/hooks/tests",
    "skills/golem-powers/human-confirm-gate/tests",
    "skills/golem-powers/heredoc-guard/tests",
    "skills/golem-powers/secret-read-guard/tests",
    "skills/golem-powers/m1-window-gate/tests",
    "scripts/tests/test_merge_gate.py",
)


def _strings(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        for item in node.elts:
            yield from _strings(item)


def _files():
    for entry in TEST_DIRS:
        path = os.path.join(ROOT, entry)
        if os.path.isfile(path):
            yield path
            continue
        for folder, dirs, names in os.walk(path):
            dirs.sort()
            for name in sorted(names):
                if name.startswith("test") and name.endswith(".py"):
                    yield os.path.join(folder, name)


def harvest():
    """Sorted unique command strings, and the number of files read."""
    found, files = set(), 0
    for path in _files():
        files += 1
        with open(path, "rb") as handle:
            tree = ast.parse(handle.read(), path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and key.value == "command":
                        found.update(_strings(value))
            elif isinstance(node, ast.Call):
                for keyword in node.keywords:
                    if keyword.arg == "command":
                        found.update(_strings(keyword.value))
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr == "parametrize" and len(node.args) > 1:
                    for item in ast.walk(node.args[1]):
                        found.update(_strings(item))
    return sorted(s for s in found if s.strip() and len(s) < 4096), files


if __name__ == "__main__":
    cases, files = harvest()
    print(len(cases), "cases from", files, "files")
