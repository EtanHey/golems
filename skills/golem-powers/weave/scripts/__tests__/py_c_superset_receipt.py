"""Superset receipt for inline and stdin script holds (golems #1645, #1654).

Runs the PY_* and SCRIPT_* tables in test_domain.py through shell_operations
from two git revisions of condense.py and
from the working tree, then prints a Markdown table and the counts:
(a) cases a base revision holds that the working tree clears, which must be 0;
(b) cases the base clears that the working tree holds, the tightening.

Inputs are parsed by the selector, never run. condense.py is loaded from git
blobs in memory. Exit 1 when (a) is not 0 or any falsifier is not held.

    python3 __tests__/py_c_superset_receipt.py [--base master] [--mid 7a6920e5]
"""
import argparse
import shutil
import subprocess
import sys
import types
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
REPO_PATH = "skills/golem-powers/weave/scripts/condense.py"


def git_blob(rev):
    git = shutil.which("git")
    if git is None:
        raise SystemExit("git not found")
    # A minimal environment: no inherited variables reach git.
    env = {"PATH": str(Path(git).parent), "LC_ALL": "C"}
    return subprocess.run([git, "show", f"{rev}:{REPO_PATH}"], cwd=SCRIPTS, env=env, check=True,
                          capture_output=True, text=True).stdout


def load(name, source):
    module = types.ModuleType(name)
    exec(compile(source, f"<{name}>", "exec"), module.__dict__)
    return module


def result(module, command, prefixes):
    """held or cleared, as DomainRules.operations reports it: a parser refusal holds."""
    try:
        operations = list(module.shell_operations(command, prefixes, causes={}))
    except (ValueError, RecursionError):
        return "held"
    return "held" if "adjudicate" in operations else "cleared"


def cases():
    sys.path.insert(0, str(TESTS))
    import test_domain
    domain = test_domain.Domain
    default = domain.PY_PREFIXES
    rows = [(f"now_held:{label}", command, default) for label, command in domain.PY_NOW_HELD]
    rows += [(f"held:{label}", command, default) for label, command in domain.PY_HELD]
    rows += [(f"relative:{i}", command, default) for i, command in enumerate(domain.PY_RELATIVE)]
    rows += [(f"substitution:{label}", command, default) for label, command, _ in domain.PY_SUBSTITUTION]
    rows += [(f"capture:{i}", command, default) for i, command in enumerate(domain.PY_CAPTURE)]
    rows += [(f"prefix:{i}", command, domain.PY_PREFIX_ARGS) for i, command in enumerate(domain.PY_PREFIX_CASES)]
    rows += [(f"not_c:{i}", command, default) for i, command in enumerate(domain.PY_NOT_C)]
    rows += [(f"falsifier:{label}", command, (extra or [default])[0])
             for label, command, *extra in domain.PY_FALSIFIERS]
    rows += [(f"falsifier:script_{label}", command, default) for label, command in domain.SCRIPT_HELD]
    rows += [(f"control:{i}", command, default) for i, command in enumerate(domain.SCRIPT_CLEAR)]
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="master")
    parser.add_argument("--mid", default="7a6920e5")
    args = parser.parse_args()
    base = load("condense_base", git_blob(args.base))
    mid = load("condense_mid", git_blob(args.mid))
    head = load("condense_head", (SCRIPTS / "condense.py").read_text())
    table, regressions, tightening, falsifiers = [], [], [], [0, 0]
    for label, command, prefixes in cases():
        row = [result(module, command, prefixes) for module in (base, mid, head)]
        table.append((label, *row))
        if row[0] == "held" and row[2] == "cleared":
            regressions.append(label)
        if row[0] == "cleared" and row[2] == "held":
            tightening.append(label)
        if label.startswith("falsifier:"):
            falsifiers[1] += 1
            falsifiers[0] += row[2] == "held"
    print(f"| case | {args.base} | {args.mid} | head |")
    print("|---|---|---|---|")
    for label, *row in table:
        print(f"| `{label}` | " + " | ".join(f"**{r}**" if r == "cleared" else r for r in row) + " |")
    print()
    print(f"cases: {len(table)}")
    print(f"held by {args.base} / {args.mid} / head: "
          + " / ".join(str(sum(row[i] == "held" for row in table)) for i in (1, 2, 3)))
    print(f"(a) {args.base} holds, head clears: {len(regressions)} {regressions}")
    print(f"(a') {args.mid} holds, head clears: "
          f"{sum(row[2] == 'held' and row[3] == 'cleared' for row in table)}")
    print(f"(b) {args.base} clears, head holds: {len(tightening)}")
    for label in tightening:
        print(f"    {label}")
    print(f"falsifiers held at head: {falsifiers[0]}/{falsifiers[1]}")
    print(f"cleared at head: {[label for label, *row in table if row[2] == 'cleared']}")
    return 1 if regressions or falsifiers[0] != falsifiers[1] else 0


if __name__ == "__main__":
    sys.exit(main())
