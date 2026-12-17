"""The test-subprocess-parent-env row's static part: which call sites hand on os.environ."""
import ast
import importlib.machinery
import importlib.util
from pathlib import Path
import textwrap

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'ratchet' / 'test-subprocess-env.py'
ROOT = Path(__file__).resolve().parents[2]


def load():
    loader = importlib.machinery.SourceFileLoader('ratchet_subprocess_env', str(SCRIPT))
    spec = importlib.util.spec_from_loader('ratchet_subprocess_env', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


SCANNER = load()


def scan(files):
    """Sorted (rel, line) sites for {rel path: source}, scanned together as one checkout."""
    trees = {rel: ast.parse(textwrap.dedent(text)) for rel, text in files.items()}
    return sorted((rel, line) for rel, line, _ in SCANNER.scan_trees(trees))


def sites(source, fixtures_source=''):
    files = {'tests/test_a.py': source}
    if fixtures_source:
        files['tests/conftest.py'] = fixtures_source
    return [line for rel, line in scan(files) if rel == 'tests/test_a.py']


@pytest.mark.parametrize('call', [
    'subprocess.run(["x"])',
    'subprocess.run(["x"], env=None)',
    'subprocess.run(["x"], env=os.environ)',
    'subprocess.run(["x"], env=dict(os.environ))',
    'subprocess.run(["x"], env=dict(os.environ, A="1"))',
    'subprocess.run(["x"], env=os.environ.copy())',
    'subprocess.run(["x"], env={**os.environ, "A": "1"})',
    'subprocess.run(["x"], env=os.environ | {"A": "1"})',
    'subprocess.Popen(["x"])',
    'subprocess.check_output(["x"])',
    'subprocess.getoutput("x")',
    'os.system("x")',
    'os.execve("x", ["x"], os.environ)',
])
def test_parent_environment_is_counted(call):
    assert sites(f'import os, subprocess\ndef test_a():\n    {call}\n') == [3]


@pytest.mark.parametrize('call', [
    'subprocess.run(["x"], env={"PATH": os.environ["PATH"], "HOME": "/h"})',
    'subprocess.run(["x"], env={"PATH": os.environ.get("PATH", "")})',
    'subprocess.run(["x"], env=dict(PATH="/bin"))',
    'os.execve("x", ["x"], {"PATH": "/bin"})',
    'print(os.environ)',
])
def test_explicit_minimal_environment_is_not_counted(call):
    assert sites(f'import os, subprocess\ndef test_a():\n    {call}\n') == []


def test_aliases_and_from_imports_are_followed():
    assert sites('''
        import subprocess as sp
        from subprocess import run as go
        from os import environ
        def test_a():
            sp.run(["x"], env=environ.copy())
            go(["x"])
    ''') == [6, 7]


def test_names_attributes_helpers_and_fixtures_are_followed():
    found = sites('''
        import os, subprocess

        def parent_env():
            env = os.environ.copy()
            env["A"] = "1"
            return env

        def minimal_env():
            return {"PATH": "/bin"}

        class T:
            def setUp(self):
                self.env = dict(os.environ)
                self.clean = {"PATH": "/bin"}

            def test_attr(self):
                subprocess.run(["x"], env=self.env)
                subprocess.run(["x"], env=self.clean)

        def test_local():
            env = {"PATH": "/bin"}
            env.update(os.environ)
            subprocess.run(["x"], env=env)

        def test_helpers():
            subprocess.run(["x"], env=parent_env())
            subprocess.run(["x"], env=minimal_env())

        def test_fixture(conftest_env, clean_env):
            subprocess.run(["x"], env=conftest_env)
            subprocess.run(["x"], env=clean_env)
    ''', fixtures_source='''
        import os
        import pytest
        @pytest.fixture
        def conftest_env(tmp_path):
            yield {**os.environ, "HOME": str(tmp_path)}
        @pytest.fixture
        def clean_env(tmp_path):
            return {"HOME": str(tmp_path)}
    ''')
    assert found == [18, 24, 27, 31]


def test_kwargs_without_env_is_counted_as_inheriting():
    assert sites('import subprocess\ndef test_a(**kw):\n    subprocess.run(["x"], **kw)\n') == [3]


# ---- B2: a comprehension that filters the parent environment still hands on the rest.
FILTERED = 'import os, subprocess\nKEEP = ("PATH", "HOME")\ndef test_a():\n    subprocess.run(["x"], env={})\n'


@pytest.mark.parametrize('expr', [
    '{k: v for k, v in os.environ.items() if k != "GOLEMS_GLOBAL_SOURCE_DIR"}',
    '{k: v for k, v in os.environ.items() if k not in ("A", "B")}',
    'dict((k, v) for k, v in os.environ.items() if not k.startswith("GIT_"))',
    '{k: os.environ[k] for k in os.environ if k != "A"}',
    '{k: v for k, v in os.environ.items() if k in KEEP or k.startswith("LC_")}',
])
def test_filtered_parent_copies_are_counted(expr):
    assert sites(FILTERED.format(expr)) == [4]


@pytest.mark.parametrize('expr', [
    '{k: v for k, v in os.environ.items() if k in ("PATH", "HOME")}',
    '{k: v for k, v in os.environ.items() if k in KEEP}',
    '{k: v for k, v in os.environ.items() if k == "PATH" or k == "HOME"}',
    '{k: os.environ[k] for k in ("PATH", "HOME") if k in os.environ}',
])
def test_positive_allow_lists_are_not_counted(expr):
    assert sites(FILTERED.format(expr)) == []


@pytest.mark.parametrize('wrapper', ['sorted', 'list', 'reversed', 'iter', 'tuple'])
def test_a_filtered_copy_through_an_order_wrapper_is_counted(wrapper):
    # Round-2 B2: sorting or listing the pairs keeps every pair, so the deny-list still leaks the rest.
    expr = '{k: v for k, v in ' + wrapper + '(os.environ.items()) if k != "DROP"}'
    assert sites(FILTERED.format(expr)) == [4]


@pytest.mark.parametrize('wrapper', ['sorted', 'list', 'tuple'])
def test_an_allow_list_through_an_order_wrapper_is_not_counted(wrapper):
    expr = '{k: v for k, v in ' + wrapper + '(os.environ.items()) if k in ("PATH", "HOME")}'
    assert sites(FILTERED.format(expr)) == []


def test_a_filtered_copy_reused_through_a_name_is_counted():
    assert sites('''
        import os, subprocess
        def test_a():
            env = {k: v for k, v in os.environ.items() if k != "X"}
            subprocess.run(["x"], env=env)
            subprocess.run(["x"], env={**env, "X": "1"})
    ''') == [5, 6]


# ---- B3: a helper parameter that defaults to None reaches env= and inherits.
HELPER = 'import subprocess\ndef run_cli(args, env=None):\n    return subprocess.run(args, env=env)\n' \
         'def test_a():\n    {}\n'


@pytest.mark.parametrize('calls, expected', [
    ('run_cli(["x"])', [3]),
    ('run_cli(["x"], env=None)', [3]),
    ('run_cli(["x"], None)', [3]),
    ('run_cli(["x"], env={"PATH": "/bin"}); run_cli(["y"])', [3]),
    ('pass', [3]),  # no caller in the file: the None default is what reaches the child
    ('run_cli(["x"], env={"PATH": "/bin"})', []),
    ('run_cli(["x"], {"PATH": "/bin"})', []),
])
def test_none_default_counts_when_a_caller_omits_it_or_passes_none(calls, expected):
    assert sites(HELPER.format(calls)) == expected


def test_method_default_omitted_by_its_callers_is_counted():
    # The shape of scripts/tests/test_workspace_lease.py: a fixture-local class whose run()
    # defaults env to None and whose other methods call self.run(...) without it.
    assert sites('''
        import subprocess, sys
        def lease(tmp_path):
            class Lease:
                def run(self, *args, ok=True, env=None):
                    return subprocess.run([sys.executable, *args], env=env)
                def reserve(self):
                    return self.run("reserve")
            return Lease()
    ''') == [6]


def test_explicit_minimal_method_callers_are_not_counted():
    assert sites('''
        import subprocess, sys
        class Lease:
            def run(self, *args, env=None):
                return subprocess.run([sys.executable, *args], env=env)
            def reserve(self):
                return self.run("reserve", env={"PATH": "/bin"})
    ''') == []


def test_none_passed_through_an_outer_helper_is_counted():
    assert sites('''
        import subprocess
        def run_cli(args, env):
            return subprocess.run(args, env=env)
        def outer(env=None):
            return run_cli(["x"], env)
        def test_a():
            outer()
    ''') == [4]


# Round-2 B3 (a): a keyword-only env is never supplied by positional unpacking or an empty `**{}`.
KWONLY = 'import subprocess\ndef run_cli(*args, env=None):\n    return subprocess.run(args, env=env)\n' \
         'def test_a():\n    {}\n'


@pytest.mark.parametrize('calls, expected', [
    ('run_cli(*["x"])', [3]),
    ('run_cli("x", **{})', [3]),
    ('run_cli(*["x"], **{})', [3]),
    ('run_cli("x", **{"env": None})', [3]),
    ('run_cli(*["x"], env={"PATH": "/bin"})', []),
    ('run_cli("x", **{"env": {"PATH": "/bin"}})', []),
])
def test_unpacking_that_cannot_supply_a_keyword_only_env_is_resolved(calls, expected):
    assert sites(KWONLY.format(calls)) == expected


# Round-2 B3 (b): a call whose arguments cannot be resolved may leave env unset: count it.
@pytest.mark.parametrize('helper, test', [
    ('def run_cli(args, env=None):', 'def test_a(**opts):\n    run_cli(["x"], **opts)'),
    ('def run_cli(args, env=None):', 'def test_a(*rest):\n    run_cli(*rest)'),
    ('def run_cli(args, env):', 'def test_a(**opts):\n    run_cli(**opts)'),
])
def test_an_unresolvable_call_counts_as_possible_inheritance(helper, test):
    assert sites(f'import subprocess\n{helper}\n    return subprocess.run(args, env=env)\n{test}\n') == [3]


# Round-2 B3 (c): None survives a plain assignment between the parameter and env=.
@pytest.mark.parametrize('calls, expected', [
    ('run_cli(["x"])', [6]),
    ('run_cli(["x"], env=None)', [6]),
    ('run_cli(["x"], env={"PATH": "/bin"})', []),
])
def test_none_propagates_through_plain_assignment(calls, expected):
    assert sites(
        'import subprocess\n'
        'def run_cli(args, env=None):\n'
        '    child = env\n'
        '    other: dict = child\n'
        '    print(other)\n'
        '    return subprocess.run(args, env=other)\n'
        f'def test_a():\n    {calls}\n') == expected


# ---- B4: a fixture resolves by pytest's rule and is read in its defining module.
PARENT_FIXTURE = '''import os
import pytest
@pytest.fixture
def child_env():
    return dict(os.environ)
'''
CLEAN_FIXTURE = '''import pytest
@pytest.fixture
def child_env():
    return {"PATH": "/bin"}
'''
USES_FIXTURE = 'import subprocess\ndef test_a(child_env):\n    subprocess.run(["x"], env=child_env)\n'


def test_conftest_fixture_is_read_with_its_own_imports():
    # The test module imports only subprocess; the fixture's os.environ comes from conftest's import.
    assert scan({'suite/conftest.py': PARENT_FIXTURE, 'suite/test_a.py': USES_FIXTURE}) == \
        [('suite/test_a.py', 3)]


def test_same_named_fixtures_in_sibling_suites_resolve_to_their_own_conftest():
    assert scan({
        'a/conftest.py': CLEAN_FIXTURE, 'a/test_a.py': USES_FIXTURE,
        'b/conftest.py': PARENT_FIXTURE, 'b/test_b.py': USES_FIXTURE,
    }) == [('b/test_b.py', 3)]


def test_nearest_fixture_wins_over_outer_conftests():
    assert scan({
        'conftest.py': PARENT_FIXTURE,
        'deep/conftest.py': CLEAN_FIXTURE, 'deep/inner/test_a.py': USES_FIXTURE,
        'own/test_b.py': CLEAN_FIXTURE + USES_FIXTURE,  # the module's own fixture wins
        'other/test_c.py': USES_FIXTURE,
    }) == [('other/test_c.py', 3)]


# Round-2 B4 (a): a fixture is known by its registered name, not its function name.
NAMED_FIXTURE = '''import os
import pytest
@pytest.fixture(name="child_env")
def make_child_env():
    return dict(os.environ)
'''


def test_a_fixture_is_indexed_by_its_registered_name():
    assert scan({'suite/conftest.py': NAMED_FIXTURE, 'suite/test_a.py': USES_FIXTURE}) == \
        [('suite/test_a.py', 3)]


def test_the_function_name_of_a_renamed_fixture_is_not_a_fixture():
    uses_function_name = 'import subprocess\ndef test_a(make_child_env):\n' \
                         '    subprocess.run(["x"], env=make_child_env)\n'
    assert scan({'suite/conftest.py': NAMED_FIXTURE, 'suite/test_a.py': uses_function_name}) == []


# Round-2 B4 (b): a fixture requesting its own name gets the next outer definition, as pytest does.
OVERRIDE_FIXTURE = '''import pytest
@pytest.fixture
def child_env(child_env):
    return child_env.copy()
'''


@pytest.mark.parametrize('files, expected', [
    ({'conftest.py': PARENT_FIXTURE, 'deep/conftest.py': OVERRIDE_FIXTURE, 'deep/test_a.py': USES_FIXTURE},
     [('deep/test_a.py', 3)]),
    ({'conftest.py': PARENT_FIXTURE, 'own/test_b.py': OVERRIDE_FIXTURE + USES_FIXTURE},
     [('own/test_b.py', 7)]),
    ({'conftest.py': PARENT_FIXTURE, 'deep/conftest.py': OVERRIDE_FIXTURE,
      'deep/own/test_c.py': OVERRIDE_FIXTURE + USES_FIXTURE},
     [('deep/own/test_c.py', 7)]),
    ({'conftest.py': CLEAN_FIXTURE, 'deep/conftest.py': OVERRIDE_FIXTURE, 'deep/test_a.py': USES_FIXTURE},
     []),
])
def test_a_fixture_requesting_its_own_name_reads_the_next_outer_one(files, expected):
    assert scan(files) == expected


# ---- B1: the probe counts as run only when the synthetic child really ran.
def probe_row(monkeypatch, capsys, probe=None, options=None):
    """Runs the real row (static scan stubbed out) against this checkout; returns (exit, out, err)."""
    monkeypatch.setattr(SCANNER, 'scan', lambda root: [])
    if probe is not None:
        monkeypatch.setattr(SCANNER, 'PROBE', probe)
    if options is not None:
        monkeypatch.setattr(SCANNER, 'PROBE_OPTIONS', options)
    try:
        code = SCANNER.main(['--root', str(ROOT)])
    except SystemExit as exit_:
        code = exit_.code
    out, err = capsys.readouterr()
    return code, out, err


@pytest.mark.parametrize('old, new', [
    # The reviewer's mutation: the test fails before it calls the helper.
    ("    marker = os.environ['RATCHET_ENV_MARKER']\n", ''),
    # The child exits, but not as expected, so it never shows its completion token.
    ('raise SystemExit(3)', 'raise SystemExit(4)'),
])
def test_a_probe_that_did_not_run_its_child_exits_2_with_no_number(monkeypatch, capsys, tmp_path, old, new):
    text = SCANNER.PROBE.read_text()
    assert old in text
    broken = tmp_path / 'probe_env_marker.py'
    broken.write_text(text.replace(old, new))
    code, out, err = probe_row(monkeypatch, capsys, probe=broken, options=([],))
    assert (code, out) == (2, '')
    assert 'did not run as designed' in err


def test_a_usage_error_other_than_the_conftest_refusal_exits_2(monkeypatch, capsys):
    code, out, err = probe_row(monkeypatch, capsys, options=([], ['--no-such-pytest-option']))
    assert (code, out) == (2, '')
    assert 'without the conftest refusal' in err


def test_the_real_probe_runs_and_the_forbidden_options_are_refused(monkeypatch, capsys):
    code, out, err = probe_row(monkeypatch, capsys)
    assert (code, out) == (0, '0\n')
    assert err.count(', refused') == len(SCANNER.PROBE_OPTIONS) - 1
    assert 'probe (repo defaults): exit 1, marker hidden' in err


# ---- B5: the probe's child gets synthetic values and a constant PATH, nothing from the parent.
def test_the_instrument_environment_reads_nothing_from_the_parent(monkeypatch):
    monkeypatch.setenv('PATH', '/parent-only-path')
    assert SCANNER.scrubbed_env()['PATH'] == SCANNER.CONSTANT_PATH == '/usr/bin:/bin'


def test_the_probe_child_env_holds_only_synthetic_values():
    test = next(n for n in ast.parse(SCANNER.PROBE.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name.startswith('test_'))
    env = next(n.value for n in ast.walk(test) if isinstance(n, ast.Assign)
               and any(isinstance(t, ast.Name) and t.id == 'env' for t in n.targets))
    values = {ast.literal_eval(k): ast.unparse(v) for k, v in zip(env.keys, env.values)}
    assert values == {
        'PATH': "'/usr/bin:/bin'",
        'RATCHET_SYNTHETIC_TOKEN': 'marker',
        'RATCHET_COMPLETION_TOKEN': "os.environ['RATCHET_PROBE_TOKEN']",
    }
