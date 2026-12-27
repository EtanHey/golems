"""The visual proof checker runs by name past the real hook, which executes nothing here."""
import pytest

from test_private_dirs import ROOT, verdict, why, world  # noqa: F401
from test_python_division import bash

CHECKER = "skills/golem-powers/pr-loop/scripts/visual-proof-check.mjs"


@pytest.mark.parametrize("command", [
    f"node {CHECKER}",
    f"""PR_BODY="$(cat .local/body.md)" PR_LABELS='["visual"]' node {CHECKER}""",
])
def test_visual_checker_is_an_ordinary_command(world, command):
    assert (ROOT / CHECKER).is_file()
    proc = bash(world, command, cwd=ROOT)
    assert verdict(proc) == "allow", why(proc)
