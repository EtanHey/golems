#!/usr/bin/env python3
"""Ratchet row `test-subprocess-parent-env`: how often golems' Python tests can show or hand on the
parent environment. Prints ONE number on stdout; every finding goes to stderr.

The number is the sum of two parts:
  1. Static sites (Python `ast`, never text regexes): in tracked test code (test_*.py, *_test.py,
     conftest.py, and any .py under a tests/ or test/ directory), each call that starts a
     subprocess and hands it the parent environment, which is one of:
       - no env= at all (the child inherits os.environ), or env=None;
       - env=os.environ, dict(os.environ), os.environ.copy(), {**os.environ}, os.environ | {...},
         copy.copy(os.environ), a comprehension that filters os.environ, also through sorted(),
         list(), reversed(), iter() or tuple() (a deny-list still hands on the rest; only a
         positive allow-list of named keys is scrubbed), or a name, self attribute, fixture or
         local helper whose value is built from one of those;
       - env=<helper parameter> when the parameter defaults to None (or a parent copy) and a
         caller in the file omits it (`*iterable` never fills a keyword-only parameter, `**{}`
         fills nothing), any caller passes None or a parent copy, or a caller's arguments cannot
         be resolved (`**kwargs` from elsewhere, `*args` reaching the parameter); None also
         survives plain assignment (`child = env`);
       - a call that cannot take an env (os.system, os.popen, subprocess.getoutput, pty.spawn...).
     A fixture is resolved by pytest's own rule (the test module, then the nearest conftest.py up
     the directory tree) under its registered name (`name=` when given), and its body is read
     with its defining module's imports. A fixture that requests its own name gets the next
     outer definition, as pytest resolves an override.
  2. Behaviour leaks (the real pytest CLI under the measured tree's own pytest config): a
     synthetic failing test whose helper takes an `env` argument holding a random marker runs
     once with no traceback options and once per forbidden option (-l, --tb=long|auto|native,
     --full-trace). Each run whose output shows the marker counts 1. A run counts as run only
     when it exits 1 with "1 failed" and shows a random completion token the synthetic child
     prints after it exits as expected; a run counts as refused only when it exits 4 with the
     root conftest's own refusal message. Any other outcome fails closed.

Known limits: the row exists to stop new common sites, not to prove there are none. The static
part does not follow getattr() or other dynamic dispatch, an env built in another module and
imported as a value, helpers called from another file, fixtures from plugins outside the repo,
or code run through exec/eval; any of those can still hand on the parent environment unseen.

Fails closed (exit 2, no number) when git, pytest or the probe fixture is missing, when no test
file is found, when a test file does not parse, or when the probe did not actually run and fail.

Usage: python3 scripts/ratchet/test-subprocess-env.py [--root <checkout>] [--no-probe]
  --root measures another checkout (for example a worktree at the bug SHA); default: this repo.
  --no-probe skips part 2 and is for local diagnosis only (the row never passes it).
"""
import argparse
import ast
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
# Builtins that hand on every item of their first argument, only reordered or re-wrapped.
ORDER_WRAPPERS = {'sorted', 'list', 'reversed', 'iter', 'tuple'}
PROBE_OPTIONS = ([],['-l'], ['--tb=long'], ['--tb=auto'], ['--tb=native'], ['--full-trace'])
# The root conftest.py's own refusal; any other usage error is not the intended refusal.
REFUSAL = 'golems tests refuse traceback options that can print a subprocess environment'
# What the synthetic child prints, before its reversed completion token, once it ran as expected.
CHILD_DONE = 'ratchet-probe-child-done:'
# The only PATH this instrument hands a child; nothing is read from the parent environment.
CONSTANT_PATH = '/usr/bin:/bin'


def die(message):
    print(f'test-subprocess-env: {message}', file=sys.stderr)
    sys.exit(2)


def test_files(root):
    git = shutil.which('git')
    if git is None:
        die('git is not on PATH')
    listed = subprocess.run([git, '-C', str(root), 'ls-files', '-z', '--', '*.py'],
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
    env = {'PATH': CONSTANT_PATH, 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'}
    env.update(extra or {})
    return env


def is_none(node):
    return isinstance(node, ast.Constant) and node.value is None


def fixture_name(function):
    """The name pytest registers `function` under (its `name=` when given), or None when it is not
    a fixture."""
    for decorator in function.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Attribute) and target.attr == 'fixture' or \
                isinstance(target, ast.Name) and target.id == 'fixture':
            if isinstance(decorator, ast.Call):
                for keyword in decorator.keywords:
                    if keyword.arg == 'name' and isinstance(keyword.value, ast.Constant) and \
                            isinstance(keyword.value.value, str):
                        return keyword.value.value
            return function.name
    return None


class Module:
    """One parsed file: import aliases, parent links and the definitions taint can follow."""

    def __init__(self, tree, rel='test_module.py', registry=None):
        self.tree = tree
        self.rel = rel
        self.registry = registry if registry is not None else {rel: self}  # rel path -> Module
        self.own_fixtures = {fixture_name(n): n for n in tree.body
                             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and fixture_name(n)}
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

    def resolve_fixture(self, name, requester=None):
        """(defining Module, FunctionDef) for fixture `name` by pytest's rule: this module's own
        fixtures first, then the nearest conftest.py up the directory tree; None when not found.
        When `requester` is itself a definition of `name` (a fixture asking for its own name), the
        request goes to the next outer definition, as pytest resolves an override."""
        candidates = [(self, self.own_fixtures[name])] if name in self.own_fixtures else []
        parts = self.rel.split('/')[:-1]
        for depth in range(len(parts), -1, -1):
            module = self.registry.get('/'.join(parts[:depth] + ['conftest.py']))
            if module is not None and module is not self and name in module.own_fixtures:
                candidates.append((module, module.own_fixtures[name]))
        for index, (_, function) in enumerate(candidates):
            if function is requester:
                candidates = candidates[index + 1:]
                break
        return candidates[0] if candidates else None

    # ------------------------------------------------------------------ taint
    def inherits(self, expr, scope, depth=0):
        """True when expr, handed to env=, leaves the child with the parent environment: None, a
        name that can hold None (a default, an assignment, a caller's argument), or a parent copy."""
        if is_none(expr):
            return True
        if isinstance(expr, ast.Name):
            return depth <= 12 and self.name_taint(expr.id, scope, depth + 1, none=True)
        return self.tainted(expr, scope, depth)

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
            if isinstance(func, ast.Name) and func.id in ORDER_WRAPPERS and expr.args:
                # sorted(os.environ.items()) and friends keep every pair, only in another order.
                return self.tainted(expr.args[0], scope, depth + 1)
            if isinstance(func, ast.Attribute) and func.attr in ('copy', 'items', 'keys'):
                return self.tainted(func.value, scope, depth + 1)
            target = self.callee(func, scope)
            return target is not None and self.returns_taint(target, depth + 1)
        if isinstance(expr, (ast.DictComp, ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            # Filtering the parent environment still hands on everything the filter lets through,
            # unless the filter is a positive allow-list of named keys.
            return any(self.tainted(g.iter, scope, depth + 1) and not self.allow_list(g)
                       for g in expr.generators)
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

    def allow_list(self, generator):
        """True when a comprehension keeps only keys named explicitly: an `if` that tests the key
        with `in <literal str collection>` or `== '<str>'` (alone, all of an `or`, or any of an `and`)."""
        target = generator.target
        if isinstance(target, ast.Tuple) and target.elts:
            target = target.elts[0]
        if not isinstance(target, ast.Name):
            return False
        return any(self.named_keys_only(cond, target.id) for cond in generator.ifs)

    def named_keys_only(self, cond, key):
        if isinstance(cond, ast.BoolOp):
            check = all if isinstance(cond.op, ast.Or) else any
            return check(self.named_keys_only(v, key) for v in cond.values)
        if not (isinstance(cond, ast.Compare) and len(cond.ops) == 1 and
                isinstance(cond.left, ast.Name) and cond.left.id == key):
            return False
        op, right = cond.ops[0], cond.comparators[0]
        if isinstance(op, ast.Eq):
            return isinstance(right, ast.Constant) and isinstance(right.value, str)
        return isinstance(op, ast.In) and self.literal_keys(right)

    def literal_keys(self, node):
        """True for a tuple/list/set of str constants, or a module-level name bound to one."""
        if isinstance(node, ast.Name):
            for item in self.tree.body:
                if isinstance(item, ast.Assign) and any(isinstance(t, ast.Name) and t.id == node.id
                                                        for t in item.targets):
                    node = item.value
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and \
                node.func.id in ('frozenset', 'set', 'tuple') and len(node.args) == 1:
            node = node.args[0]
        return isinstance(node, (ast.Tuple, ast.List, ast.Set)) and bool(node.elts) and \
            all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts)

    def callers(self, function):
        """(Call, bound-argument offset) for every call in this file that can reach `function`."""
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return []
        method = isinstance(self.parent.get(function), ast.ClassDef)
        static = any(isinstance(d, ast.Name) and d.id == 'staticmethod' for d in function.decorator_list)
        offset = 1 if method and not static else 0
        found = []
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not method and isinstance(func, ast.Name) and func.id == function.name:
                found.append((node, 0))
            elif method and isinstance(func, ast.Attribute) and func.attr == function.name and \
                    self.ref(func) is None:
                found.append((node, offset))
        return found

    @staticmethod
    def argument(call, function, name, offset):
        """('passed', expr), ('missing', None) or ('unknown', None) for parameter `name` at call.
        A `**{...}` literal with string keys is read like keywords (`**{}` supplies nothing); any
        other `**mapping` is unknown. `*iterable` can only fill a positional parameter, never a
        keyword-only one."""
        unknown_mapping = False
        for keyword in call.keywords:
            if keyword.arg == name:
                return 'passed', keyword.value
            if keyword.arg is None:
                mapping = keyword.value
                if isinstance(mapping, ast.Dict) and all(isinstance(k, ast.Constant) and isinstance(k.value, str)
                                                         for k in mapping.keys):
                    for key, value in zip(mapping.keys, mapping.values):
                        if key.value == name:
                            return 'passed', value
                else:
                    unknown_mapping = True
        positional = [a.arg for a in function.args.posonlyargs + function.args.args]
        if name in positional:
            index = positional.index(name) - offset
            if any(isinstance(a, ast.Starred) for a in call.args[:max(index, 0) + 1]):
                return 'unknown', None
            if 0 <= index < len(call.args):
                return 'passed', call.args[index]
        if unknown_mapping:
            return 'unknown', None
        return 'missing', None

    def param_taint(self, function, name, depth, none):
        """True when parameter `name` of `function` can carry the parent environment (or, with
        none=True, None) from its default or from what a caller in this file passes."""
        check = self.inherits if none else self.tainted
        args = function.args
        defaults = dict(zip(reversed([a.arg for a in args.posonlyargs + args.args]), reversed(args.defaults)))
        defaults.update({a.arg: d for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is not None})
        default = defaults.get(name)
        missing_inherits = default is not None and check(default, function, depth)
        calls = self.callers(function)
        if not calls:
            return missing_inherits  # a default nobody in this file overrides reaches the child
        for call, offset in calls:
            kind, value = self.argument(call, function, name, offset)
            if kind == 'missing' and missing_inherits:
                return True
            if kind == 'unknown':
                return True  # unresolvable arguments: never assume they supplied a scrubbed env
            if kind == 'passed':
                scope = self.enclosing(call, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
                if check(value, scope, depth):
                    return True
        return False

    def returns_taint(self, function, depth):
        key = ('ret', id(function))
        if key not in self.memo:
            self.memo[key] = False  # recursion guard
            self.memo[key] = any(isinstance(n, (ast.Return, ast.Yield)) and self.tainted(n.value, function, depth)
                                 for n in ast.walk(function))
        return self.memo[key]

    def assigned_taint(self, body_owner, matches, scope, depth, none=False):
        """Any assignment or .update() inside body_owner that matches and carries the environment
        (or, with none=True, can leave the name None)."""
        # With none=True a plain `child = env` keeps whatever None `env` can hold.
        check = (lambda value: self.inherits(value, scope, depth)) if none else \
            (lambda value: self.tainted(value, scope, depth))
        for node in ast.walk(body_owner):
            if isinstance(node, ast.Assign) and any(matches(t) for t in node.targets):
                if check(node.value):
                    return True
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and matches(node.target):
                if check(node.value):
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

    def name_taint(self, name, scope, depth, none=False):
        key = ('name', name, id(scope), none)
        if key in self.memo:
            return self.memo[key]
        self.memo[key] = False
        is_name = lambda t: isinstance(t, ast.Name) and t.id == name
        result, owner, local = False, scope, False
        while owner is not None and not result and not local:
            # Assignments in this function (nested bodies included), then its parameters.
            result = self.assigned_taint(owner, is_name, owner, depth, none)
            args = owner.args
            params = args.posonlyargs + args.args + args.kwonlyargs
            if any(a.arg == name for a in params):
                local = True  # a parameter shadows every outer binding
                result = result or self.param_taint(owner, name, depth, none)
                fixture = self.resolve_fixture(name, requester=owner)
                if not result and fixture is not None:
                    module, function = fixture
                    result = module.returns_taint(function, depth)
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
            elif self.inherits(env, scope):
                yield node.lineno, f'{module}.{attr} env= can be None (a default or a caller), so it inherits'


def scan_trees(trees):
    """Sites for {rel path: ast.Module}; every file sees the others' conftest.py fixtures."""
    registry = {}
    for rel, tree in trees.items():
        registry[rel] = Module(tree, rel, registry)
    return [(rel, line, why) for rel, module in registry.items() for line, why in module.sites()]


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
    found = scan_trees(parsed)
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
            token = secrets.token_hex(16)
            env = scrubbed_env({'HOME': str(home), 'TMPDIR': str(scratch), 'PYTHONDONTWRITEBYTECODE': '1',
                                'RATCHET_ENV_MARKER': marker, 'RATCHET_PROBE_TOKEN': token})
            run = subprocess.run([sys.executable, '-m', 'pytest', '-p', 'no:cacheprovider', *config, *options,
                                  str(target.relative_to(root))],
                                 cwd=root, env=env, capture_output=True, text=True, timeout=120)
            output = run.stdout + run.stderr
            label = ' '.join(options) or '(repo defaults)'
            # The child prints the token reversed, so only a child that ran can put it in the log.
            ran = run.returncode == 1 and '1 failed' in output and CHILD_DONE + token[::-1] in output
            refused = bool(options) and run.returncode == 4 and REFUSAL in output
            if not (ran or refused):
                die(f'probe {label}: pytest exit {run.returncode} without '
                    + ('the conftest refusal' if run.returncode == 4 and options else
                       '"1 failed" and the synthetic child\'s completion token')
                    + '; it did not run as designed')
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
