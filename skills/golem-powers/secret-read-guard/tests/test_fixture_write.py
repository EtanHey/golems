"""The real hook inspects each request. It never executes the sample program."""
import pytest

from test_lookup_print import check  # noqa: F401
from test_private_dirs import verdict, why


SAMPLE = "path = '/tmp/sample-home/.claude/projects/demo/log.jsonl'"


def write(target="test_sample.py", body=SAMPLE):
    return f"from pathlib import Path; Path('{target}').write_text(\"\"\"{body}\"\"\")"


def document(program):
    return "python3 - <<'PY'\n" + program + "\nPY"


@pytest.fixture
def checkout(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    return repo


def test_literal_fixture_in_checkout(check, checkout):
    proc = check(document(write()))
    assert verdict(proc) == "allow", why(proc)


def test_absolute_fixture_in_checkout(check, checkout):
    proc = check(document(write(str(checkout.resolve() / "test_sample.py"))))
    assert verdict(proc) == "allow", why(proc)


def test_inline_source_in_linked_checkout(check, tmp_path):
    (tmp_path / "repo/.git").write_text("gitdir: ../metadata")
    proc = check("""python3 -c 'from pathlib import Path; Path("example.ts").write_text("/tmp/home/.claude/projects/demo")'""")
    assert verdict(proc) == "allow", why(proc)


# Controls. Only a single literal write in a checkout qualifies.
@pytest.mark.parametrize("command", [
    document(write("../outside.py")),
    document(write("notes.md")),
    document(write("missing/test.py")),
    document(write("linked/out.py")),
    document(write("other/page.py")),
    document(write("other/inside.py")),
    document(write(body="~/.claude/projects/demo")),
    document(write(body=SAMPLE + "\n~/.claude/projects/demo")),
    document(write(body=SAMPLE + "\n'/opt/example/.claude/projects/demo'")),
    document(write(body=SAMPLE + "\n/** title */")),
    document(write(body=SAMPLE + "\n/* title */")),
    document("# coding: latin-1\n" + write()),
    document(write() + "; print('data')"),
    document(write("other/second.py")),
    document(write() + "; print(Path('test_sample.py').read_text())"),
    document(write() + "; exec(Path('test_sample.py').read_text())"),
    document(write()) + "\npython3 test_sample.py",
    document(write()).replace("'PY'", "PY"),
    document(write()).replace('"""path', 'f"""path'),
    document("print(open('/tmp/home/.claude/projects/demo').read())"),
    document("from pathlib import Path; Path('/tmp/home/.claude/projects/demo').write_text('x')"),
])
def test_other_calls_stay_private(check, checkout, command):
    (checkout / "other/page.py").symlink_to(checkout.parent / "outside.py")
    (checkout / "other/inside.py").symlink_to(checkout / "docs/heavy-run.md")
    (checkout / "other/second.py").hardlink_to(checkout / "docs/setup.md")
    proc = check(command)
    assert verdict(proc) == "deny" and "agent session folder" in why(proc), proc.stdout


def test_no_checkout_control(check, tmp_path):
    proc = check(document(write()), fake_home=tmp_path)
    assert verdict(proc) == "deny" and "agent session folder" in why(proc)


def test_absolute_outside_control(check, checkout):
    proc = check(document(write(str(checkout.resolve().parent / "outside.py"))), fake_home=checkout.parent)
    assert verdict(proc) == "deny" and "agent session folder" in why(proc)


def test_other_policy_control(check, checkout):
    proc = check(document(write(body=SAMPLE + "\nprint(os.environ)")))
    assert verdict(proc) == "deny" and "could not check" not in why(proc)
