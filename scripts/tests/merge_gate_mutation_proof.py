#!/usr/bin/env python3
"""Mutation proof for hooks/merge-gate.py: each mutant must make test_merge_gate.py fail.

Usage: python3 scripts/tests/merge_gate_mutation_proof.py
Each mutant is a copy of the hook in a scratch tree whose skills/ links back to this
checkout, so it loads the same human-confirm reader. Exit 0 only when the unmutated copy
passes and every mutant is caught.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HOOK = REPO / 'hooks' / 'merge-gate.py'
TESTS = REPO / 'scripts' / 'tests' / 'test_merge_gate.py'
# The Codex and whole-chain classes run the checked-in hook by its fixed path, so they
# cannot see a mutant; the rest runs the hook named by MERGE_GATE_HOOK.
SELECT = 'not Codex and not RegisteredChain'

MUTANTS = [
    ('pin not required', "    if not merge.sha:\n", "    if False:\n"),
    ('delete-branch allowed', "    if merge.delete:\n", "    if False:\n"),
    ('auto-merge allowed', "    if merge.auto or merge.queue:\n", "    if merge.queue:\n"),
    ('preflight exit status ignored', "ready = code == 0 and any(", "ready = any("),
    ('admin without ADMIN-ELIGIBLE', "    if merge.admin and 'ADMIN-ELIGIBLE", "    if False and 'ADMIN-ELIGIBLE"),
    ('non-default base gated', "    if not default or base != default:\n", "    if not default:\n"),
    ('other owners gated', "    if owner and owner.casefold() != OWNER:\n        return None",
     "    if False:\n        return None"),
    ('preflight from the working folder', "Path.home() / '.golems' / 'current' / 'scripts' / 'merge-preflight'",
     "Path('merge-preflight').resolve()"),
    ('unreadable text refused', "            if STRICT.search(command):\n", "            if True:\n"),
    ('short SHA accepted', "SHA = re.compile(r'[0-9a-f]{40}')", "SHA = re.compile(r'[0-9a-fA-F]{7,40}')"),
    ('GraphQL auto-merge allowed', "'enablePullRequestAutoMerge': 'auto'", "'enablePullRequestAutoMerge': None"),
    ('preflight never times out', "cwd=scratch, capture_output=True, text=True, timeout=remaining)",
     "cwd=scratch, capture_output=True, text=True)"),
    ('stack merge allowed', "    if merge.stack:\n", "    if False:\n"),
    ('help treated as a merge', "    if flags.get('help') or flags.get('disable-auto'):\n",
     "    if flags.get('disable-auto'):\n"),
]


def run(source, scratch):
    tree = Path(tempfile.mkdtemp(dir=scratch))
    (tree / 'hooks').mkdir()
    (tree / 'skills').symlink_to(REPO / 'skills')
    target = tree / 'hooks' / 'merge-gate.py'
    target.write_text(source)
    env = {**os.environ, 'MERGE_GATE_HOOK': str(target)}
    proc = subprocess.run([sys.executable, '-m', 'pytest', str(TESTS), '-q', '-x', '-p', 'no:cacheprovider',
                           '-k', SELECT], capture_output=True, text=True, env=env, cwd=REPO)
    return proc.returncode


def main():
    original = HOOK.read_text()
    with tempfile.TemporaryDirectory() as scratch:
        if run(original, scratch) != 0:
            print('BASELINE FAILED: the unmutated copy does not pass')
            return 1
        print('baseline: unmutated copy passes')
        survivors = 0
        for name, old, new in MUTANTS:
            if original.count(old) != 1:
                print(f'NOT APPLIED  {name}: pattern found {original.count(old)} times')
                survivors += 1
                continue
            code = run(original.replace(old, new), scratch)
            caught = code != 0
            survivors += not caught
            print(f'{"CAUGHT  " if caught else "SURVIVED"}  {name}')
        print(f'{len(MUTANTS) - survivors}/{len(MUTANTS)} mutants caught')
        return 1 if survivors else 0


if __name__ == '__main__':
    sys.exit(main())
