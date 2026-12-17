#!/usr/bin/env python3
"""Ratchet row `test-subprocess-parent-env`: how often golems' Python tests can show or hand on the
parent environment. Prints ONE number on stdout; every finding goes to stderr.

The number is the sum of two parts:
  1. Static sites (Python `ast`, never text regexes): in tracked test code (test_*.py, *_test.py,
     conftest.py, and any .py under a tests/ or test/ directory), each call that starts a
     subprocess and hands it the parent environment, which is one of:
       - no env= at all (the child inherits os.environ), or env=None;
       - env=os.environ, dict(os.environ), os.environ.copy(), {**os.environ}, os.environ | {...},
         copy.copy(os.environ), or a name, self attribute, fixture or local helper whose value
         is built from one of those;
       - a call that cannot take an env (os.system, os.popen, subprocess.getoutput, pty.spawn...).
  2. Behaviour leaks (the real pytest CLI under the measured tree's own pytest config): a
     synthetic failing test whose helper takes an `env` argument holding a random marker runs
     once with no traceback options and once per forbidden option (-l, --tb=long|auto|native,
     --full-trace). Each run whose output shows the marker counts 1. A refused run (usage error,
     exit 4) shows nothing and counts 0.

Fails closed (exit 2, no number) when git, pytest or the probe fixture is missing, when no test
file is found, when a test file does not parse, or when the probe did not actually run and fail.

Usage: python3 scripts/ratchet/test-subprocess-env.py [--root <checkout>] [--no-probe]
  --root measures another checkout (for example a worktree at the bug SHA); default: this repo.
  --no-probe skips part 2 and is for local diagnosis only (the row never passes it).
"""
import argparse
import ast
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import warnings

HERE = Path(__file__).resolve().parent
PROBE = HERE / 'fixtures' / 'test-subprocess-env' / 'probe_env_marker.py'
TEST_PATH = re.compile(r'(^|/)(tests?/.*\.py|test_[^/]*\.py|[^/]*_test\.py|conftest\.py)$')
SKIP_PARTS = {'docs.local', 'node_modules', '.worktrees', 'vendor', 'third_party'}

SUBPROCESS_ENV = {'run', 'call', 'check_call', 'check_output', 'Popen'}
SUBPROCESS_NO_ENV = {'getoutput', 'getstatusoutput'}
ASYNCIO_ENV = {'create_subprocess_exec', 'create_subprocess_shell'}
OS_NO_ENV = {'system', 'popen', 'execl', 'execlp', 'execv', 'execvp', 'spawnl', 'spawnlp', 'spawnv', 'spawnvp'}
OS_ENV_POSITIONAL = {'execve': 2, 'execvpe': 2, 'spawnve': 3, 'spawnvpe': 3, 'posix_spawn': 2, 'posix_spawnp': 2}
OS_ENV_LAST = {'execle', 'execlpe', 'spawnle', 'spawnlpe'}
PROBE_OPTIONS = ([], ['-l'], ['--tb=long'], ['--tb=auto'], ['--tb=native'], ['--full-trace'])


def die(message):
    print(f'test-subprocess-env: {message}', file=sys.stderr)
    sys.exit(2)


def test_files(root):
    listed = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--', '*.py'],
                            capture_output=True, text=True, env=scrubbed_env())
    if listed.returncode != 0:
        die(f'git ls-files failed in {root}: {listed.stderr.strip()}')
    files = [p for p in listed.stdout.split('\0')
             if p and TEST_PATH.search(p) and not SKIP_PARTS.intersection(p.split('/'))]
    if not files:
        die(f'no tracked Python test files under {root}; refusing to read 0')
    return sorted(files)


def scrubbed_env(extra=None):
    """The minimal environment this instrument gives its own children."""
    env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'}
    env.update(extra or {})
    return env


class Module:
    """One parsed file: import aliases, parent links and the definitions taint can follow."""

    def __init__(self, tree, fixtures):
        self.tree = tree
        self.fixtures = fixtures  # name -> FunctionDef, from this file and every conftest.py
        self.parent = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                self.parent[child] = node
        self.mods = {'subprocess': set(), 'os': set(), 'asyncio': set(), 'pty': set(), 'copy': set()}
        self.names = {}  # local name -> (module, attribute)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in self.mods:
                        self.mods[alias.name].add(alias.asname or alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module in self.mods:
                for alias in node.names:
                    self.names[alias.asname or alias.name] = (node.module, alias.name)
        self.functions = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        self.memo = {}

    def ref(self, node):
        """(module, attribute) when node names e.g. subprocess.run or os.environ, else None."""
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            for module, aliases in self.mods.items():
                if node.value.id in aliases:
                    return module, node.attr
        if isinstance(node, ast.Name) and node.id in self.names:
            return self.names[node.id]
        return None

    def enclosing(self, node, kinds):
        node = self.parent.get(node)
        while node is not None and not isinstance(node, kinds):
            node = self.parent.get(node)
        return node

    # ------------------------------------------------------------------ taint
    def tainted(self, expr, scope, depth=0):
        """True when expr evaluates to the parent environment or a copy of it."""
        if expr is None or depth > 12:
            return False
        if self.ref(expr) == ('os', 'environ'):
            return True
        if isinstance(expr, ast.Call):
            func = expr.func
            if isinstance(func, ast.Name) and func.id == 'dict':
                return any(self.tainted(a, scope, depth + 1) for a in expr.args) or \
                    any(self.tainted(k.value, scope, depth + 1) for k in expr.keywords if k.arg is None)
            if self.ref(func) in (('copy', 'copy'), ('copy', 'deepcopy')):
                return any(self.tainted(a, scope, depth + 1) for a in expr.args)
            if isinstance(func, ast.Attribute) and func.attr in ('copy', 'items'):
                return self.tainted(func.value, scope, depth + 1)
            target = self.callee(func, scope)
            return target is not None and self.returns_taint(target, depth + 1)
        if isinstance(expr, ast.Dict):
            return any(k is None and self.tainted(v, scope, depth + 1) for k, v in zip(expr.keys, expr.values))
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitOr):
            return self.tainted(expr.left, scope, depth + 1) or self.tainted(expr.right, scope, depth + 1)
        if isinstance(expr, ast.IfExp):
            return self.tainted(expr.body, scope, depth + 1) or self.tainted(expr.orelse, scope, depth + 1)
        if isinstance(expr, ast.BoolOp):
            return any(self.tainted(v, scope, depth + 1) for v in expr.values)
        if isinstance(expr, ast.Name):
            return self.name_taint(expr.id, scope, depth + 1)
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name) and expr.value.id == 'self':
            return self.attr_taint(expr.attr, scope, depth + 1)
        return False

    def callee(self, func, scope):
        if isinstance(func, ast.Name):
            return self.functions.get(func.id)
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == 'self':
            cls = self.enclosing(scope, ast.ClassDef) if scope is not None else None
            if cls is not None:
                for item in cls.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == func.attr:
                        return item
        return None

    def returns_taint(self, function, depth):
        key = ('ret', id(function))
        if key not in self.memo:
            self.memo[key] = False  # recursion guard
            self.memo[key] = any(isinstance(n, (ast.Return, ast.Yield)) and self.tainted(n.value, function, depth)
                                 for n in ast.walk(function))
        return self.memo[key]

    def assigned_taint(self, body_owner, matches, scope, depth):
        """Any assignment or .update() inside body_owner that matches and carries the environment."""
        for node in ast.walk(body_owner):
            if isinstance(node, ast.Assign) and any(matches(t) for t in node.targets):
                if self.tainted(node.value, scope, depth):
                    return True
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and matches(node.target):
                if self.tainted(node.value, scope, depth):
                    return True
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if item.optional_vars is not None and matches(item.optional_vars) and \
                            self.tainted(item.context_expr, scope, depth):
                        return True
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and \
                    node.func.attr == 'update' and matches(node.func.value):
                if any(self.tainted(a, scope, depth) for a in node.args):
                    return True
        return False

    def name_taint(self, name, scope, depth):
        key = ('name', name, id(scope))
        if key in self.memo:
            return self.memo[key]
        self.memo[key] = False
        is_name = lambda t: isinstance(t, ast.Name) and t.id == name
        result, owner, local = False, scope, False
        while owner is not None and not result and not local:
            # Assignments in this function (nested bodies included), then its parameters.
            result = self.assigned_taint(owner, is_name, owner, depth)
            args = owner.args
            params = args.posonlyargs + args.args + args.kwonlyargs
            if any(a.arg == name for a in params):
                local = True  # a parameter shadows every outer binding
                defaults = list(zip(reversed(args.posonlyargs + args.args), reversed(args.defaults))) + \
                    [(a, d) for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is not None]
                result = result or any(a.arg == name and self.tainted(d, owner, depth) for a, d in defaults)
                fixture = self.fixtures.get(name)
                if not result and fixture is not None and fixture is not owner:
                    result = self.returns_taint(fixture, depth)
            owner = self.enclosing(owner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
        if not result and not local:
            for node in self.tree.body:
                if isinstance(node, (ast.Assign, ast.AnnAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    if any(is_name(t) for t in targets) and self.tainted(node.value, None, depth):
                        result = True
        self.memo[key] = result
        return result

    def attr_taint(self, attr, scope, depth):
        cls = self.enclosing(scope, ast.ClassDef) if scope is not None else None
        if cls is None:
            return False
        key = ('attr', attr, id(cls))
        if key not in self.memo:
            self.memo[key] = False
            is_attr = lambda t: isinstance(t, ast.Attribute) and t.attr == attr and \
                isinstance(t.value, ast.Name) and t.value.id == 'self'
            self.memo[key] = any(self.assigned_taint(f, is_attr, f, depth) for f in cls.body
                                 if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)))
        return self.memo[key]

    # ------------------------------------------------------------------ sites
    def sites(self):
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Call):
                continue
            ref = self.ref(node.func)
            if ref is None:
                continue
            module, attr = ref
            scope = self.enclosing(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
            env, takes_env = None, True
            if module == 'subprocess' and attr in SUBPROCESS_ENV or module == 'asyncio' and attr in ASYNCIO_ENV:
                env = next((k.value for k in node.keywords if k.arg == 'env'), None)
            elif module == 'subprocess' and attr in SUBPROCESS_NO_ENV or module == 'pty' and attr == 'spawn' \
                    or module == 'os' and attr in OS_NO_ENV:
                takes_env = False
            elif module == 'os' and attr in OS_ENV_POSITIONAL:
                index = OS_ENV_POSITIONAL[attr]
                env = node.args[index] if len(node.args) > index else \
                    next((k.value for k in node.keywords if k.arg == 'env'), None)
            elif module == 'os' and attr in OS_ENV_LAST:
                env = node.args[-1] if node.args else None
            else:
                continue
            if not takes_env:
                yield node.lineno, f'{module}.{attr} cannot take an env, so the child inherits os.environ'
            elif env is None:
                if any(k.arg is None for k in node.keywords):
                    yield node.lineno, f'{module}.{attr} with **kwargs and no env= (inherits unless kwargs carry one)'
                else:
                    yield node.lineno, f'{module}.{attr} without env= inherits os.environ'
            elif isinstance(env, ast.Constant) and env.value is None:
                yield node.lineno, f'{module}.{attr} env=None inherits os.environ'
            elif self.tainted(env, scope):
                yield node.lineno, f'{module}.{attr} env= is built from os.environ'


def scan(root):
    files = test_files(root)
    parsed = {}
    for rel in files:
        path = root / rel
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', SyntaxWarning)  # e.g. an invalid escape in a fixture string
                parsed[rel] = ast.parse(path.read_bytes(), filename=rel)
        except (OSError, SyntaxError, ValueError) as error:
            die(f'cannot parse {rel}: {error.__class__.__name__}: {error}')
    conftest_fixtures = {}
    for rel, tree in parsed.items():
        if rel.endswith('conftest.py'):
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    conftest_fixtures.setdefault(node.name, node)
    found = []
    for rel, tree in parsed.items():
        fixtures = dict(conftest_fixtures)
        fixtures.update({n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))})
        for line, why in Module(tree, fixtures).sites():
            found.append((rel, line, why))
    print(f'test-subprocess-env: scanned {len(files)} test files', file=sys.stderr)
    return found


def probe(root):
    """Runs the synthetic failing test under root's own pytest config; returns the leak count."""
    if not PROBE.is_file():
        die(f'probe fixture missing: {PROBE}')
    if subprocess.run([sys.executable, '-c', 'import pytest'], env=scrubbed_env(),
                      capture_output=True).returncode != 0:
        die(f'pytest is not importable by {sys.executable}')
    scratch_parent = root / 'docs.local'
    scratch_parent.mkdir(exist_ok=True)
    leaks = 0
    with tempfile.TemporaryDirectory(prefix='ratchet-env-probe-', dir=scratch_parent) as scratch:
        scratch = Path(scratch)
        target = scratch / 'probe_env_marker.py'
        shutil.copyfile(PROBE, target)
        home = scratch / 'home'
        home.mkdir()
        # The measured checkout's own config, named explicitly: a checkout without one (a bug SHA
        # in <repo>/.worktrees/) must not pick up an enclosing checkout's pytest.ini instead.
        config = ['-c', str(root / 'pytest.ini')]
        if not (root / 'pytest.ini').is_file():
            (scratch / 'empty.ini').write_text('[pytest]\n')
            config = ['-c', str(scratch / 'empty.ini'), '--rootdir', str(root), '--confcutdir', str(root)]
        for options in PROBE_OPTIONS:
            marker = 'RATCHETMARK' + secrets.token_hex(12)
            env = scrubbed_env({'HOME': str(home), 'TMPDIR': str(scratch), 'PYTHONDONTWRITEBYTECODE': '1',
                                'RATCHET_ENV_MARKER': marker})
            run = subprocess.run([sys.executable, '-m', 'pytest', '-p', 'no:cacheprovider', *config, *options,
                                  str(target.relative_to(root))],
                                 cwd=root, env=env, capture_output=True, text=True, timeout=120)
            output = run.stdout + run.stderr
            label = ' '.join(options) or '(repo defaults)'
            if run.returncode == 4 and not options:
                die('the probe run with the repo defaults was refused; it must run and fail')
            if run.returncode == 1 and '1 failed' not in output:
                die(f'probe {label}: exit 1 without "1 failed"; it did not run as designed')
            if run.returncode not in (1, 4):
                die(f'probe {label}: unexpected pytest exit {run.returncode}')
            shown = marker in output
            leaks += shown
            verdict = 'SHOWS the marker' if shown else ('refused' if run.returncode == 4 else 'marker hidden')
            print(f'test-subprocess-env: probe {label}: exit {run.returncode}, {verdict}', file=sys.stderr)
    return leaks


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--root', type=Path, default=HERE.parents[1])
    parser.add_argument('--no-probe', action='store_true')
    options = parser.parse_args(argv)
    root = options.root.resolve()
    if not (root / '.git').exists():
        die(f'{root} is not a git checkout')
    found = scan(root)
    for rel, line, why in found:
        print(f'{rel}:{line}: {why}', file=sys.stderr)
    print(f'test-subprocess-env: {len(found)} static sites', file=sys.stderr)
    leaks = 0 if options.no_probe else probe(root)
    print(f'test-subprocess-env: {leaks} probe runs showed the marker', file=sys.stderr)
    print(len(found) + leaks)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
