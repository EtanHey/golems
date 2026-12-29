"""Only send the programs to the hook for a decision."""
import pytest

from test_code_text import document
import test_private_dirs as fixtures
from test_private_dirs import verdict, why
from test_python_division import bash

world = fixtures.world


@pytest.mark.parametrize("code", [
    r'text = text.replace("/**\n * Old", "// Old")',
    'text.find("/** ")',
    '"/**" in text',
    '"/**" not in text',
    r'text.index("header\n/** ")',
    'text.count("""header\n/**""")',
    *[f'text.{method}("/**")' for method in
      ("rfind", "startswith", "endswith", "split")],
])
def test_search_opening(world, code):
    proc = bash(world, document('text = "sample"\n' + code))
    assert verdict(proc) == "allow", why(proc)


@pytest.mark.parametrize("code", [
    'glob.glob("/**")', 'open("/**")', 'os.listdir("/**")',
    'subprocess.run("/**", shell=True)', 'os.system("/**")',
    'text.replace("old", "/**")', 'pattern = "/**"', 'text.find("/**"',
    'import os\nos.replace("/**", "new")', 'import os as files\nfiles.replace("/**", "new")',
    'text.find("/**" " ")', 'text.find(f"/**")', 'text.find("/**" + suffix)',
    'text.find("prefix /**")', 'text.find("/** /**")',
    'text.find("/**/more")', 'text.find("/**more")', 'text.find(r"/**" " ")',
    'from pkg import files\nfiles.replace("/**", "new")',
    'import pkg.files\npkg.files.replace("/**", "new")',
    'from pkg import *\nfiles.replace("/**", "new")',
    'text.find("/** " "more")', 'text.other("/**")', '"/**" == text',
    'import pkg\n"/**" in pkg',
    'text.find("/**")\nopen("/**")',
    'text.find("/**")\nopen("{other}")',
])
def test_other_openings_stay_private(world, code):
    proc = bash(world, document('text = "sample"\n' + code))
    assert verdict(proc) == "deny", proc.stdout
    assert "agent session folder" in why(proc), why(proc)
