"""A literal search and division can share one program."""
import sys

import pytest

from test_code_text import document
import test_private_dirs as fixtures
from test_private_dirs import verdict, why
from test_python_division import bash

world = fixtures.world


@pytest.mark.parametrize("expr", [
    'size / 2**30', 'round(used/2**30, 1)', 'round((used)/2**30, 1)', 'size /2**30',
    pytest.param('f"{size/2**30:.1f}"', marks=pytest.mark.skipif(
        sys.version_info < (3, 12), reason="unreliable f-string offsets")),
    pytest.param('f"{(size)/2**30:.1f}"', marks=pytest.mark.skipif(
        sys.version_info < (3, 12), reason="unreliable f-string offsets")),
])
def test_division_with_search(world, expr):
    proc = bash(world, document('text = "sample"\nsize = 123\nused = size\ntext.find("/**")\nprint(' + expr + ')'))
    assert verdict(proc) == "allow", why(proc)


@pytest.mark.parametrize("expr", ['"/2**30"', 'f"size /2**30"', 'open("{other}")', '(Path("/"))/2**30',
                                  '(size)/2**power', '(size)/base**30'])
def test_path_with_search(world, expr):
    proc = bash(world, document('text = "sample"\ntext.find("/**")\nprint(' + expr + ')'))
    assert verdict(proc) == "deny", proc.stdout
    assert "agent session folder" in why(proc), why(proc)
