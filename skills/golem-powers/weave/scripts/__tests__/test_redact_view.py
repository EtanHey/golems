"""Synthetic, isolated CLI probes. No installed scanner tree or session roots needed."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import condense
import privacy_gate
import redact_view

CLI = SCRIPTS / "redact_view.py"
LABEL = "U0001"


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def identifier():
    return "-".join("b" * n for n in (8, 4, 4, 4, 12))


def address():
    return "someone" + "@" + "mail" + ".org"


def reader_check():
    # Frozen r3 reader, including its path checks. Undo its CLI umask.
    path = Path(__file__).parent / "fixtures/d1gate1599r3.py.txt"
    previous = os.umask(0o077)
    try:
        return runpy.run_path(str(path))["cred_shapes"]
    finally:
        os.umask(previous)


def probes():
    marker = "<redacted:cred-shapes>"
    value = "made" + "up"
    jwt = ".".join(("ey" + "J" + "abc", "part", "end"))
    url = "https" + "://user:"
    host = "@" + "localhost/path"
    yield "equals", "password" + "=" + value + ", ok", "password" + marker + ", ok"
    yield "colon", "API_KEY" + " : " + value + "; ok", "API_KEY" + marker + "; ok"
    yield "quoted", '"token"' + ': "' + value + ' more", ok', '"token"' + marker + ", ok"
    yield "escaped-name", r"\n" + "db_pwd" + "='" + value + "'", r"\ndb_pwd" + marker
    yield "jwt", jwt, marker
    yield "escaped-jwt", r"\n" + jwt, r"\n" + marker
    yield "url", url + value + host, url + marker + host


class RedactView(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "docs.local"
        self.run_dir = self.root / "run"
        self.out = self.run_dir / "private"
        self.out.mkdir(mode=0o700, parents=True)
        self.selection = self.run_dir / "selection"
        self.screen = self.run_dir / "screen.json"
        self.pin = self.scanners()

    def scanners(self):
        # Tiny external scanner interfaces with the same clean reports as the gate.
        # Refuse a surviving marker and exercise the second index independently.
        versions = dict(gate=privacy_gate.digest(Path(privacy_gate.__file__).read_bytes()),
                        grep=privacy_gate.digest(privacy_gate.GREP.read_bytes()))
        definitions = {
            "redact-secrets": r"""
PATTERNS = [('fixture', re.compile(r'()(ghp_[A-Za-z0-9]{30,})'))]
SAFE = re.compile('^placeholder')
""",
            "shapes": r"""
RX = {'fixture': re.compile(rb'rk_test_[A-Za-z0-9_]{8,}')}
""",
            "redact-email": r"""
EMAIL = re.compile(r'(?<![a-z0-9-])([a-z0-9-]{1,64})@([a-z]+\.([a-z]+))')
def keep(local, domain, tld):
    return False
""",
        }
        for name in privacy_gate.clean_reports(1):
            extra = name in ("shapes", "hotvals")
            folder = "phase2/claude-stages/tool" if extra else "pilot/tool"
            start = 3 if name == "hotvals" else 1 if name == "residual-count" else 2
            code = "import re, sys, json\nfrom pathlib import Path\n" + definitions.get(name, "")
            code += f"""
if __name__ == "__main__":
    paths = sys.argv[{start}:]
    reports = { {i: privacy_gate.clean_reports(i)[name] for i in range(1, 6)}!r}
    if {name!r} == 'hotvals' and 'side/' in sys.argv[2]:
        if any(b'history-only' in Path(p).read_bytes() for p in paths):
            sys.exit(2)
    report = reports[len(paths)]
    print(report if {name!r} in ('residual-count', 'redact-secrets') else json.dumps(report))
"""
            versions[name] = write(self.root / folder / (name + ".py"), code.encode())
        index = dict(path="current.json", receipt="build.json",
                     built_utc="2026-01-02T00:00:00Z", required_since="2026-01-01T00:00:00Z")
        index["receipt_sha256"] = write(self.run_dir / "build.json", {})
        for key, path in [("sha256", index["path"]), ("historical_sha256", "side/hotvals/HASHES.json")]:
            index[key] = write(self.root / path, {"global": ["a" * 64], "scoped": {}})
        scripts = {n: privacy_gate.digest((SCRIPTS / n).read_bytes())
                   for n in ("privacy_gate.py", "condense.py", "domain_source.py")}
        return dict(scanner_versions=versions, scripts=scripts, index=index)

    def fixture(self, group, body, *, unknown=False, flags=None, extra=()):
        records = [dict(type="session_meta", payload=dict(id="fixture")),
                   dict(type="turn_context", payload=dict(turn_id="turn")),
                   dict(type="response_item", payload=dict(type="message", role="user", content=body))]
        if unknown:
            records.append(dict(type="event_msg", payload=dict(type="unmapped")))
        records.extend(extra)
        self.copy = self.run_dir / "fixture.jsonl"
        write(self.copy, b"".join(json.dumps(row).encode() + b"\n" for row in records))
        stat = self.copy.stat()
        unit = dict(schema_version=1, mac="M4", provider="codex", reasons=["cwd"], uncertainty=[],
                    unit_id=condense.native_key("codex", "fixture"),
                    copies=[dict(src=str(self.copy), size=stat.st_size, mtime=stat.st_mtime, uncertainty=[])])
        inventory = write(self.selection / "inventory/domain-units.jsonl", json.dumps(unit).encode() + b"\n")
        wanted = dict(unit=LABEL, events=1, records=len(records), body_bytes=len(body.encode()),
                      kinds={"owner": 1}, flags=flags or [])
        scripts = self.pin["scripts"]
        checks = write(self.selection / "checks.json", dict(input_sha256=inventory, rows=[wanted],
                       selector=scripts["condense.py"], decoder=scripts["domain_source.py"]))
        pin = write(self.run_dir / "entry/release-pin.json", self.pin)
        failed = dict(unit=LABEL, events=1, receipt=dict(admitted=False, blocked=group))
        rescan = write(self.run_dir / "rescan.json", dict(checks=checks, rows=[failed],
                       gate=scripts["privacy_gate.py"]))
        row = dict(unit=LABEL, status="held", scanner=group, receipt_row_zero_based=0,
                   body_bytes=wanted["body_bytes"])
        self.anchor = write(self.screen, dict(pin_before=pin, pin_after=pin, checks=checks, rescan=rescan,
                                              rows=[row], exit=0))

    def invoke(self, reason=None, *, command=(CLI,), forbidden=None):
        proc = subprocess.run([sys.executable, "-I", "-B", *command, "--root", self.root, "--run", self.run_dir,
                               "--selection", self.selection, "--screen", self.screen, "--screen-sha256",
                               self.anchor, "--output", self.out, "--unit", LABEL],
                              capture_output=True, timeout=30)
        if forbidden:
            self.assertFalse(forbidden.encode() in proc.stdout + proc.stderr)
        self.assertFalse(bool(proc.stderr))
        self.assertEqual(proc.returncode, 2 if reason else 0)
        receipt = json.loads(proc.stdout)
        self.assertEqual(receipt["unit"], LABEL)
        self.assertEqual(receipt["exit"], proc.returncode)
        self.assertEqual(receipt.get("reason"), reason)
        if reason:
            self.assertFalse(list(self.out.iterdir()))
            self.assertIn(receipt["step"], ("project", "mask", "expected"))
            self.assertRegex(receipt["at"], r"^\w+:\d+$")
            self.assertTrue(receipt["error"].isidentifier())
        else:
            self.assertFalse({"step", "error", "at"} & receipt.keys())
        return receipt

    def masked(self, group, value):
        self.fixture(group, "א " + value + " then " + value)
        proof = self.invoke()
        self.assertEqual(proof["before"][group], 2)
        self.assertEqual(sum(proof["after"].values()), 0)
        self.assertEqual(proof["parts"], 1)
        view = self.out / LABEL / "view.json"
        self.assertEqual(view.stat().st_mode & 0o777, 0o600)
        self.assertEqual(view.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(proof["bytes"], view.stat().st_size)
        self.assertEqual(proof["sha256"], privacy_gate.digest(view.read_bytes()))
        marker = "<redacted:" + group + ">"
        self.assertTrue(json.loads(view.read_bytes())["prefixes"] == ["א " + marker + " then " + marker])
        self.assertFalse(value in json.dumps(proof))

    def test_widened(self):
        self.masked("widened", identifier())

    def test_secret(self):
        self.masked("redact-secrets", "gh" + "p_" + "z" * 30)

    def test_email(self):
        self.masked("redact-email", address())

    def test_shapes(self):
        self.masked("shapes", "rk" + "_test_" + "a" * 12)

    def test_reader_shapes(self):
        reader = reader_check()
        root = self.out
        for label, probe, expected in probes():
            with self.subTest(shape=label):
                self.out = root / label
                self.out.mkdir(mode=0o700)
                self.fixture("widened", identifier() + " " + probe)
                proof = self.invoke()
                view = self.out / LABEL / "view.json"
                self.assertFalse(bool(reader([view])), "r3 refused published view")
                self.assertEqual(proof["before"]["cred-shapes"], 1)
                self.assertEqual(sum(proof["after"].values()), 0)
                body, = json.loads(view.read_bytes())["prefixes"]
                self.assertTrue(body == "<redacted:widened> " + expected)
                for data in (body.encode(), view.read_bytes()):
                    self.assertFalse(list(redact_view.cred_shapes(data)))

    def test_reader_controls(self):
        controls = "max_tokens=4096 token_count=12 https://localhost/path ordinary prose"
        self.fixture("widened", identifier() + " " + controls)
        proof = self.invoke()
        view = self.out / LABEL / "view.json"
        self.assertFalse(bool(reader_check()([view])))
        self.assertEqual(json.loads(view.read_bytes())["prefixes"], ["<redacted:widened> " + controls])
        self.assertEqual(proof["before"].get("cred-shapes", 0), 0)

    def test_quoted_delimiters(self):
        value = json.dumps('left' + '" , ' + 'right')
        for quoted in (value, json.dumps(value)[1:-1]):
            text = ("private_key" + "=" + quoted).encode()
            self.assertEqual(list(redact_view.cred_shapes(text + b", next")), [(11, len(text))])

    def test_overlapping_shapes(self):
        jwt = ".".join(("ey" + "J" + "abc", "part", "end"))
        self.fixture("widened", identifier() + " secret" + "=" + jwt + ", ok")
        proof = self.invoke()
        self.assertEqual(proof["before"]["cred-shapes"], 2)
        view = self.out / LABEL / "view.json"
        self.assertFalse(bool(reader_check()([view])))
        body, = json.loads(view.read_bytes())["prefixes"]
        self.assertTrue(body.endswith(", ok") and jwt not in body)

    def test_reader_body_residual(self):
        # The widened marker creates a name boundary absent from the input.
        self.fixture("widened", identifier() + "pwd" + "=" + "made" + "up")
        self.assertEqual(self.invoke("residual")["after"]["cred-shapes"], 1)

    def test_reader_encoded_residual(self):
        # Only the closing JSON quote supplies the required non-space.
        self.fixture("widened", identifier() + " token" + "=")
        self.assertEqual(self.invoke("residual")["after"]["cred-shapes"], 1)

    def test_survivor(self):
        # Replacing the identifier exposes a previously overlong email local part.
        self.fixture("widened", identifier() + "a" * 32 + address())
        self.assertEqual(self.invoke("residual")["after"]["redact-email"], 1)

    def test_size(self):
        self.fixture("widened", identifier() + "漢" * 100001)
        proof = self.invoke("size")
        self.assertEqual(proof["bound"], 300000)
        self.assertGreater(proof["bytes"], proof["bound"])

    def diagnostic(self, receipt, step, error, function, script, statement):
        lines = (SCRIPTS / script).read_text().splitlines()
        line, = [n for n, code in enumerate(lines, 1) if statement in code]
        self.assertEqual((receipt["step"], receipt["error"], receipt["at"]),
                         (step, error, f"{function}:{line}"))

    def argument_hold(self, *command):
        proc = subprocess.run([sys.executable, "-I", "-B", *command, "--unit", "X"],
                              capture_output=True, timeout=30)
        self.assertFalse(proc.stderr)
        self.assertEqual(proc.returncode, 2)
        proof = json.loads(proc.stdout)
        self.assertEqual((proof["exit"], proof["reason"], proof["error"]),
                         (2, "arguments", "ValueError"))
        return proof

    def test_symlinked_scripts(self):
        link = self.root / "current"
        link.symlink_to(SCRIPTS, target_is_directory=True)
        self.diagnostic(self.argument_hold(link / CLI.name), "project", "ValueError",
                        "error", "redact_view.py", 'raise ValueError("arguments")')

    def test_no_script_frame(self):
        # Point the diagnostics root away from all compiled code in this process.
        proof = self.argument_hold("-c", f"""
import sys
sys.path.insert(0, {str(SCRIPTS)!r})
import redact_view as cli
cli.__file__ = {str(self.root / CLI.name)!r}
sys.exit(cli.main())
""")
        self.assertNotIn("at", proof)

    def test_mask_no_text(self):
        marker = "fixture" + "-private" + "-field"
        path = self.root / "pilot/tool/redact-email.py"
        code = path.read_bytes().replace(b"return False", b"raise KeyError(local)")
        self.pin["scanner_versions"]["redact-email"] = write(path, code)
        self.fixture("redact-email", marker + "@" + "mail.org")
        proof = self.invoke("record", forbidden=marker)
        self.assertFalse(marker in json.dumps(proof))
        self.diagnostic(proof, "mask", "KeyError", "spans", "redact_view.py",
                        'if not self.email["keep"]')

    def test_expected(self):
        self.fixture("widened", identifier())
        # Remove provenance at the projection boundary to exercise the real oracle.
        command = ("-c", f"""
import sys
sys.path.insert(0, {str(SCRIPTS)!r})
import redact_view as cli
project = cli.redact_projection.project
def malformed(unit, wanted):
    return dict(project(unit, wanted), stream="")
cli.redact_projection.project = malformed
sys.exit(cli.main())
""")
        self.diagnostic(self.invoke("record", command=command), "expected", "InvalidView",
                        "expected", "view_pack.py", "require(set(header) ==")

    def test_distinct_projection_require_sites(self):
        self.fixture("widened", identifier(), unknown=True)
        unknown = self.invoke("record")
        self.fixture("widened", identifier(), extra=[
            dict(type="turn_context", payload=dict(turn_id=""))])
        empty_turn = self.invoke("record")
        self.assertNotEqual(unknown["at"], empty_turn["at"])
        self.diagnostic(unknown, "project", "ValueError", "_project",
                        "redact_projection.py", "require(len(rows) == 1)")
        self.diagnostic(empty_turn, "project", "ValueError", "_project",
                        "redact_projection.py", "require(label(current))")

    def test_mismatch(self):
        self.fixture("widened", identifier())
        write(self.root / "pilot/tool/redact-email.py", b"raise RuntimeError()")
        self.invoke("scanner")

    def test_history(self):
        self.fixture("widened", identifier() + " history-only")
        self.invoke("gate")

    def test_unreadable(self):
        self.fixture("widened", identifier())
        self.copy.unlink()
        self.invoke("record")

    def test_selector(self):
        self.fixture("widened", identifier(), flags=["uncertain"])
        self.invoke("selection")

    def test_action_and_mirror(self):
        value = identifier()
        mirror = dict(type="UserMessage", content=[dict(type="Text", text=value)])
        action = dict(type="CommandExecution", id="one", command="echo " + value,
                      aggregated_output=address(), exit_code=0)
        self.fixture("widened", value, extra=[dict(type="event_msg", payload=dict(
            type="item_completed", item=item)) for item in (mirror, action)])
        proof = self.invoke()
        self.assertEqual(proof["before"]["widened"], 2)
        self.assertEqual(proof["before"]["redact-email"], 1)
        data = (self.out / LABEL / "view.json").read_bytes()
        self.assertFalse(value.encode() in data or address().encode() in data)
        rows = json.loads(data)["rows"]
        self.assertEqual([r[2] for r in rows], ["ask", "call", "result"])
        self.assertEqual(rows[1][3]["call_id"], rows[2][3]["call_id"])

    def test_unknown_nested_setting(self):
        settings = dict(type="thread_settings_applied", nested=dict(message="new"))
        self.fixture("widened", identifier(), extra=[dict(type="event_msg", payload=settings)])
        self.invoke("record")

    def test_manifest_overhead(self):
        self.fixture("widened", identifier() + "漢" * 99980)
        proof = self.invoke("size")
        self.assertGreater(proof["bytes"], proof["bound"])

    def test_unbound_screen(self):
        self.fixture("widened", identifier())
        self.anchor = "0" * 64
        self.invoke("selection")

    def test_indirect_output(self):
        self.fixture("widened", identifier())
        link = self.run_dir / "indirect"
        link.symlink_to(self.out)
        self.out = link
        self.invoke("scope")


if __name__ == "__main__":
    unittest.main()
