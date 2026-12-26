#!/usr/bin/env python3
"""Mutation proof for hooks/merge-gate.py: each mutant must make test_merge_gate.py fail.

Usage: python3 scripts/tests/merge_gate_mutation_proof.py
The checkout's files (tracked and new, as they are on disk) are exported once into a
scratch tree; each mutant replaces that tree's hooks/merge-gate.py and runs the WHOLE
suite there, so the Codex adapter and the registered-chain classes load the mutant too.
Exit 0 only when the unmutated export passes and every mutant is caught.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HOOK_REL = 'hooks/merge-gate.py'

MUTANTS = [
    ('pin not required', "    if not merge.sha:\n", "    if False:\n"),
    ('delete-branch allowed', "    if merge.delete:\n", "    if False:\n"),
    ('auto-merge allowed', "    if merge.auto or merge.queue:\n", "    if merge.queue:\n"),
    ('preflight exit status ignored', "ready = code == 0 and any(", "ready = any("),
    ('admin without ADMIN-ELIGIBLE', "    if merge.admin and 'ADMIN-ELIGIBLE", "    if False and 'ADMIN-ELIGIBLE"),
    ('static admin allowed', "        if merge.admin:\n", "        if False:\n"),
    ('non-default base gated', "    return base == default\n", "    return True\n"),
    ('other owners gated', "    return bool(owner) and owner.casefold() != OWNER", "    return False"),
    ('other owner after the lookup gated', "    if found[1].casefold() != OWNER:\n        return None",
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
    ('literal loops not unrolled', "commands.operations(unroll_loops(command), cwd)", "commands.operations(command, cwd)"),
    ('loop name bound elsewhere ignored', "            if binds(name, stream, {o['name_start'] for o in same}):\n",
     "            if False:\n"),
    ('a for word anywhere is a loop', "if item.get('text') != 'for' or not item.get('cmd') or not item.get('plain'):",
     "if item.get('text') != 'for':"),
    ('a non-literal loop of the same name ignored', "            if any(not o['values'] for o in same):\n",
     "            if False:\n"),
    ('heredoc loop bodies unrolled', "            if '<<' in body:\n", "            if False:\n"),
    ('brace range without a limit', "            if abs(high - low) + 1 > RANGE_LIMIT:\n", "            if False:\n"),
    ('default lookup repeated per PR', "    if key not in EVENT['defaults']:\n", "    if True:\n"),
    ('default lookup takes all the time',
     "        limit = min(time.monotonic() + EVENT['lookup_seconds'], deadline - EVENT['reserve_seconds'])\n",
     "        limit = deadline\n"),
    ('unknown number let through', "    if merge.unknown:\n", "    if False:\n"),
    ('half outage refuses every base', "        return base in USUAL_DEFAULTS", "        return True"),
    ('half outage lets master through', "        return base in USUAL_DEFAULTS", "        return False"),
    ('missing base read as a side branch', "    if base is None:\n", "    if False:\n"),
    ('base change in the same call allowed', "    if merge.retarget:  #", "    if False:  #"),
    ('GH_REPO ignored', "        if repo is None and 'GH_REPO' in env:", "        if False:"),
    ('repo flag between pr and merge missed', "        if rest[:1] == ['pr']:", "        if False:"),
    ('owner/repo placeholders read as an owner', "    if owner == '{owner}' or name == '{repo}':", "    if False:"),
    ('branch merge into the default allowed', "    if into_default(merge.branch_base, default):", "    if False:"),
    ('remote T3 merge without a number allowed', "    if merge.kind == 't3' and merge.environment and not",
     "    if False and merge.environment and not"),
    ('missing folder used for the lookup', "    if named:\n        return event_cwd", "    if named:\n        return merge.cwd"),
    ('more than one PR allowed', "    if len(positional) > 1:\n", "    if False:\n"),
    ('missing option value allowed', "                        problem = problem or f'{arg} has no value'\n",
     "                        pass\n"),
    # The Codex (--static) path's preflight receipt.
    ('static merge without a receipt', "        problem = receipt_problem(repo, number, merge.sha, base, base_commit)\n",
     "        problem = None\n"),
    ('receipt for another repo accepted', "receipt.get('repo') != repo.lower() or ", ""),
    ('receipt PR number of any type', "type(receipt.get('pr')) is not int or ", ""),
    ('receipt for another PR accepted', " or receipt['pr'] != number:\n", ":\n"),
    ('receipt for another head accepted', "    if receipt.get('head') != sha:\n", "    if False:\n"),
    ('running receipt not named', "    if receipt.get('verdict') == 'RUNNING':\n", "    if False:\n"),
    ('red receipt accepted', "    if receipt.get('verdict') not in GREEN:\n", "    if False:\n"),
    ('receipt time of any type', "    if type(stamp) not in (int, float):\n        return None\n",
     "    if False:\n        return None\n"),
    ('huge integer time crashes the check', "    except OverflowError:\n        return None\n",
     "    except ZeroDivisionError:\n        return None\n"),
    ('infinite or NaN time accepted', "return time.time() - stamp if math.isfinite(stamp) else None",
     "return time.time() - stamp"),
    ('future receipt within a second accepted', "    if age < 0:\n", "    if age < -1:\n"),
    ('old receipt accepted', "    if age > RECEIPT_MAX_AGE:\n", "    if age > RECEIPT_MAX_AGE + 1:\n"),
    ('a receipt exactly 15 minutes old refused', "    if age > RECEIPT_MAX_AGE:\n", "    if age >= RECEIPT_MAX_AGE:\n"),
    ('receipt for another base branch accepted', "    if receipt.get('base') != base:", "    if False:"),
    ('stale pin left to preflight', "    if merge.sha != head:  #", "    if False:  #"),
    ('missing head read as a stale pin', "    if not head or not SHA.fullmatch(head):\n", "    if False:\n"),
    ('preflight and merge in one call allowed', "        if merge.with_preflight:\n", "        if False:\n"),
    ('merge-preflight not recognised', "    if base == 'merge-preflight':\n        return True\n",
     "    if False:\n        return True\n"),
    ('merge-preflight through python not recognised', "    return re.fullmatch(r'python[0-9.]*', base or '') is not None and any(",
     "    return False and any("),
    ('command words not watched', "    commands.syntax.wrapper_payload = command_word\n", ""),
    ('receipt from another script accepted', " or script != os.path.realpath(installed):", ":"),
    ('receipt without an installed script accepted', "    if not installed.is_file() or script", "    if script"),
    ('receipt for an older base accepted', "    if receipt.get('base_commit') != base_commit:\n",
     "    if False:\n"),
    ('missing base commit accepted', "        if not SHA.fullmatch(str(base_commit or '')):\n", "        if False:\n"),
    ('two merges into one default branch allowed', "        if repo.casefold() in landed:\n", "        if False:\n"),
    ('two merges counted across repositories', "        landed.add(repo.casefold())\n", "        landed.update(('etanhey/golems', 'etanhey/brainlayer'))\n"),
    ('repo spelling hides the second merge', "        if repo.casefold() in landed:\n", "        if repo in landed:\n"),
    ('base commit not read', "'number,url,baseRefName,baseRefOid,headRefOid'", "'number,url,baseRefName,headRefOid'"),
    ('symlinked receipt followed', "os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK", "os.O_RDONLY | os.O_NONBLOCK"),
    ('FIFO receipt blocks the check', "os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK", "os.O_RDONLY | os.O_NOFOLLOW"),
    ('oversized receipt read', "    if len(raw) > RECEIPT_MAX_BYTES:\n", "    if False:\n"),
    ('non-object receipt read', "    if not isinstance(data, dict):\n", "    if False:\n"),
    # No mutant for catching RecursionError: a 4 KiB nested receipt raises it only on older
    # Pythons (3.9); 3.12 and later parse it, so the suite cannot tell the catch is gone.
]


def export(scratch):
    """Copy every tracked or new (not ignored) file as it is on disk."""
    tree = Path(scratch) / 'tree'
    tree.mkdir()
    names = subprocess.run(['git', 'ls-files', '-z', '-co', '--exclude-standard'], cwd=REPO, check=True,
                           capture_output=True, env=child_env()).stdout
    pack = subprocess.run(['tar', '--null', '-T', '-', '-cf', '-'], input=names, cwd=REPO, check=True,
                          capture_output=True, env=child_env()).stdout
    subprocess.run(['tar', '-xf', '-', '-C', str(tree)], input=pack, check=True, env=child_env())
    return tree


def child_env():
    """Named keys only: the suite builds its own environment for every hook it runs."""
    return {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': os.environ.get('HOME', ''),
            'TMPDIR': tempfile.gettempdir()}


def run(tree, source):
    (tree / HOOK_REL).write_text(source)
    proc = subprocess.run([sys.executable, '-m', 'pytest', 'scripts/tests/test_merge_gate.py', '-q', '-x', '-n', '4',
                           '-p', 'no:cacheprovider'], capture_output=True, text=True, env=child_env(), cwd=tree)
    return proc


def main():
    original = (REPO / HOOK_REL).read_text()
    with tempfile.TemporaryDirectory() as scratch:
        tree = export(scratch)
        baseline = run(tree, original)
        if baseline.returncode != 0:
            print('BASELINE FAILED: the unmutated export does not pass')
            print(baseline.stdout, baseline.stderr, sep='\n', file=sys.stderr)
            return 1
        print('baseline: unmutated export passes')
        survivors = 0
        for name, old, new in MUTANTS:
            if original.count(old) != 1:
                print(f'NOT APPLIED  {name}: pattern found {original.count(old)} times')
                survivors += 1
                continue
            result = run(tree, original.replace(old, new))
            if result.returncode == 1:  # pytest reported a test failure
                print(f'CAUGHT    {name}', flush=True)
                continue
            survivors += 1
            if result.returncode == 0:
                print(f'SURVIVED  {name}', flush=True)
            else:
                print(f'INCOMPLETE  {name}: pytest exit {result.returncode}', flush=True)
                print(result.stdout, result.stderr, sep='\n', file=sys.stderr)
        print(f'{len(MUTANTS) - survivors}/{len(MUTANTS)} mutants caught')
        return 1 if survivors else 0


if __name__ == '__main__':
    sys.exit(main())
