"""Send synthetic edits to the hook without running them."""
import pytest

from test_code_text import document
import test_private_dirs as fixtures
from test_private_dirs import verdict, why
from test_python_division import bash
from python_division import documentation_text

world = fixtures.world
SEARCH = 'text.find("/**")'
BOUND = 'text = "sample"\n'
NAMES = """exec eval compile globals locals vars setattr delattr getattr __import__
importlib builtins __builtins__ types ctypes""".split()


@pytest.mark.parametrize("statement", [
    "class C: pass", "def fn(): pass", "async def fn(): pass", "lambda: 0",
    "obj.attr = 1", "del obj.attr", "from pkg import *", "global x", "nonlocal x",
    *NAMES, "import types as t", "from importlib import util", "obj.eval",
])
def test_program_context(statement):
    code = BOUND + statement + "\n" + SEARCH
    assert documentation_text(code) == code


@pytest.mark.parametrize("statement", [
    "import other", "import re as regex", "from os import getcwd", "from pathlib import Path as P",
    "from pathlib import PurePath", "from .pathlib import Path", "obj.other", "obj.__name__",
    "some__name", 'type("T", (), {})', 'unknown[3] = "x"', "del unknown[3]",
])
def test_closed_program(world, statement):
    code = BOUND + statement + "\n" + SEARCH
    assert documentation_text(code) == code
    assert verdict(bash(world, document(code))) == "deny", statement


def test_ordinary_edit(world):
    code = r'''import pathlib, re, sys, json
path = pathlib.Path(sys.argv[1])
if not path.exists():
    sys.exit(1)
text = path.read_text()
pos = text.find("/**")
text = text.replace("/**\n * Old", "// Old")
path.write_text(text)
print(json.dumps([pos, re.search("Old", text).group()]), file=sys.stdout)
'''
    proc = bash(world, document(code))
    assert verdict(proc) == "allow", why(proc)


@pytest.mark.parametrize("prefix", [
    "", "class C: pass\ntext = C()", "class C(str):\n def find(self, term): pass\ntext = C()",
    "text = types.SimpleNamespace(find=fn)", "def text(): pass\ntext.find = fn",
    "class C: find = pkg.fn\ntext = C()", 'text = __import__("pkg")', "import pkg\ntext = pkg",
    'text = "abc"\ntext = unknown', "text = other\nother = text", 'text = r"abc"',
    'text = "abc"\ntext += other', 'text = "abc"\ntext *= "x"', 'text = x = "abc"',
    'text = "abc"\nfor text in items: pass', 'text = "abc"\nwith obj as text: pass',
    'text = "abc"\ntext, x = items', 'text = "abc"\nimport pkg as text',
    'text = "abc"\n(text := other)', 'text = "abc"\ndel text',
    'text = "abc"\ntry: pass\nexcept E as text: pass',
    'text = "abc"\nmatch x:\n case text: pass',
    'text = "abc".other()', 'text = unknown.strip()', 'text = open("file").other()',
    'open = fn\ntext = open("file").read()', 'text = fn("file").read()',
    'with fn("file") as f: text = f.read()', 'with open("file") as f: pass\nf = obj\ntext = f.read()',
    'f = open("file")\ntext = f.read()', 'text = Path("file").read_text()',
    'from other import Path\ntext = Path("file").read_text()',
    'from pathlib import Path\nPath = fn\ntext = Path("file").read_text()',
    'import other as pathlib\ntext = pathlib.Path("file").read_text()',
    'import pathlib\ntext = pathlib.Other("file").read_text()',
    'from pathlib import Path\np = Path("file")\np = obj\ntext = p.read_text()',
    'from pathlib import Path\np = Path("file")\nq = p\ntext = q.read_text()',
])
def test_uncertain_receiver(world, prefix):
    proc = bash(world, document(prefix + "\n" + SEARCH))
    assert verdict(proc) == "deny", prefix
    assert "agent session folder" in why(proc)


@pytest.mark.parametrize("code", [
    BOUND + 'text.partition("/**")', '"/**" not in unknown',
    'class C:\n def __contains__(self, term): pass\n"/**" in C()',
])
def test_other_uses(world, code):
    assert verdict(bash(world, document(code))) == "deny"


@pytest.mark.parametrize("read", [
    'from pathlib import Path\np = Path("file")\ntext = p.read_text()',
    'from pathlib import Path\ntext = Path("file").read_text()',
    'import pathlib\n\ntext = pathlib.Path("file").read_text(encoding="utf8")',
    'text = open("file").read()', 'with open("file") as f:\n text = f.read()',
    's = "sample"\ntext = s.strip().lstrip().rstrip().lower().upper()\ntext += "x"',
])
def test_file_edit(world, read):
    code = read + r'''
assert "/**\n" in text
text = text.replace("/**\n * Old", "// Old")
open("file", "w").write(text)
'''
    proc = bash(world, document(code))
    assert verdict(proc) == "allow", why(proc)
