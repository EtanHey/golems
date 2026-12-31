"""Readable text and repository writes use the same synthetic fixture."""
import random
import runpy
import string
from pathlib import Path

GUARD = Path(__file__).resolve().parents[1]
SEPARATORS = ("", '"', "=", ":", r"\n", r"\t", r"\r", r"\u003d", r"\x3d",
              "%0A", "%3D", "\x1b[31m", r"\033[0m", r"\\n", "%253D")


def sample():
    return "glpat-" + "".join(random.Random(2006).choices(string.ascii_letters + string.digits, k=22))


def test_readable_text_preserves_separators():
    reader = runpy.run_path(str(GUARD / "scripts/masked-read.py"))
    value = sample()
    for sep in SEPARATORS:
        actual = reader["mask_text"](sep + value + " end")
        if actual != sep + reader["redact"](value) + " end":
            raise AssertionError("unexpected mask or changed surrounding text")


def test_write_keeps_rule_name():
    judge = runpy.run_path(str(GUARD / "hooks/secret_write.py"))["credential_kind"]
    value = sample()
    kind = judge(value)
    assert kind
    for sep in SEPARATORS:
        assert judge(sep + value) == kind
