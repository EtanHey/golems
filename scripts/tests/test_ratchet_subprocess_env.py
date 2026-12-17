"""The test-subprocess-parent-env row's static part: which call sites hand on os.environ."""
import ast
import importlib.machinery
import importlib.util
from pathlib import Path
import textwrap

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'ratchet' / 'test-subprocess-env.py'


def load():
    loader = importlib.machinery.SourceFileLoader('ratchet_subprocess_env', str(SCRIPT))
    spec = importlib.util.spec_from_loader('ratchet_subprocess_env', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


SCANNER = load()


def sites(source, fixtures_source=''):
    fixtures = {}
    for text in (fixtures_source, source):
        for node in ast.parse(textwrap.dedent(text)).body:
            if isinstance(node, ast.FunctionDef):
                fixtures[node.name] = node
    tree = ast.parse(textwrap.dedent(source))
    fixtures.update({n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)})
    return sorted(line for line, _ in SCANNER.Module(tree, fixtures).sites())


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
        def conftest_env(tmp_path):
            yield {**os.environ, "HOME": str(tmp_path)}
        def clean_env(tmp_path):
            return {"HOME": str(tmp_path)}
    ''')
    assert found == [18, 24, 27, 31]


def test_kwargs_without_env_is_counted_as_inheriting():
    assert sites('import subprocess\ndef test_a(**kw):\n    subprocess.run(["x"], **kw)\n') == [3]
