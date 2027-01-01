"""Readable text and repository writes use the same synthetic fixture."""
import random
import runpy
import string
from pathlib import Path

GUARD = Path(__file__).resolve().parents[1]
SEPARATORS = ("", '"', "=", ":",  # as they are, then written as a code
              r"\n", r"\t", r"\r", r"\u003d", r"\x3d",
              "%0A", "%3D", "\x1b[31m", r"\033[0m", r"\\n", "%253D",
              r"\b", r"\f", r"\u0022", r"\u0026", r"\u2028", r"\x20", r"\012",
              "%20", "%22", "%26", "%2F", "%3A")


def sample():
    return "glpat-" + "".join(random.Random(2006).choices(string.ascii_letters + string.digits, k=22))


def test_readable_text_preserves_separators():
    reader = runpy.run_path(str(GUARD / "scripts/masked-read.py"))
    value = sample()
    for sep in SEPARATORS:
        actual = reader["mask_text"](sep + value + " end")
        if actual != sep + reader["redact"](value) + " end":
            raise AssertionError("unexpected mask or changed surrounding text")


def test_named_value_ends_at_a_written_line_break():
    judge = runpy.run_path(str(GUARD / "hooks/secret_write.py"))["credential_kind"]
    line = "api_key=" + "".join(random.Random(2006).choices(string.ascii_letters + string.digits, k=40))
    kind = judge(line)
    assert kind
    for end in (r"\n", r"\nnext=1", r"\u000a", "\\"):
        assert judge(line + end) == kind


def test_names_and_addresses_after_a_written_sign():
    reader = runpy.run_path(str(GUARD / "scripts/masked-read.py"))
    judge = runpy.run_path(str(GUARD / "hooks/secret_write.py"))["credential_kind"]
    value = "".join(random.Random(2006).choices(string.ascii_letters + string.digits, k=24))
    for before, after in (("api_key=", ""), ("postgres://user:", "@db.example.com/x")):
        for sep in SEPARATORS[4:]:
            line = "a" + sep + before + value + after
            assert judge(line)
            assert value not in reader["mask_text"](line)
    for sign in (r"\u003d", r"\x3d", "%3D", "%253D", r"\u003a", "%3A"):
        line = "api_key" + sign + value
        assert judge(line)
        assert value not in reader["mask_text"](line)


def test_address_after_a_long_word():
    reader = runpy.run_path(str(GUARD / "scripts/masked-read.py"))
    value = "".join(random.Random(2006).choices(string.ascii_letters + string.digits, k=24))
    for before in ("x" * 40, "9", "a" * 33 + "+", "_"):
        assert value not in reader["mask_text"](before + "https://user:" + value + "@db.example.com")
    assert value not in reader["mask_text"]("x" * 40 + "://user:" + value + "@db.example.com")


def test_write_keeps_rule_name():
    judge = runpy.run_path(str(GUARD / "hooks/secret_write.py"))["credential_kind"]
    value = sample()
    kind = judge(value)
    assert kind
    for sep in SEPARATORS:
        assert judge(sep + value) == kind
