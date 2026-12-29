"""Synthetic commands sent only to the read guard."""
import pytest

from test_lookup_print import check  # noqa: F401
from test_private_dirs import verdict, why


@pytest.mark.parametrize("interpreter", ["bun", "python3"])
def test_assignment_before_lookup(check, tmp_path, interpreter):
    tool = tmp_path / "repo/tool"
    tool.write_bytes(b"binary\x00data/*")
    proc = check(f"X=1 command -v {interpreter} {tool}")
    assert verdict(proc) == "allow", why(proc)


# Controls. Reading files and running programs still go through policy.
@pytest.mark.parametrize("command", [
    "X=1 command cat .env",
    "X=1 command -p cat .env",
    "X=1 command -v bun tool < .env",
    "X=1 command -v bun tool; cat .env",
    "X=1 command -v bun .env",
    "X=1 command -v bun $(cat .env)",
    "X=1 command python3 -c 'print(open(\".env\").read())'",
])
def test_assignment_keeps_real_reads(check, tmp_path, command):
    (tmp_path / "repo/.env").touch()
    proc = check(command)
    assert verdict(proc) == "deny" and "could not check" not in why(proc), proc.stdout
