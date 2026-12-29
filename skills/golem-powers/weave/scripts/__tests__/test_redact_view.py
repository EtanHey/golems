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
import redact_projection
import redact_view
import view_pack
from test_privacy_gate import attachment_cases, attachment_round2_cases, whole_link_wraps, wrap_controls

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


def completed(**fields):
    return dict(type="event_msg", payload=dict(type="item_completed", item=fields))


def agent_message(body):
    return dict(type="response_item", payload=dict(type="message", role="assistant", content=body))


def agent_mirror(*parts, **fields):
    return completed(type="AgentMessage", content=[dict(text=part, **fields) for part in parts])


def response(name, arguments, output):
    return [dict(type="response_item", payload=dict(type="function_call", name=name, call_id="r",
                                                    arguments=json.dumps(arguments))),
            dict(type="response_item", payload=dict(type="function_call_output", call_id="r", output=output))]


def secret():
    return "gh" + "p_" + "x" * 32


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

    def fixture(self, group, body, *, unknown=False, flags=None, extra=(), dump_row=json.dumps,
                session_id="fixture", message=True, wanted_patch=None):
        records = [dict(type="session_meta", payload=dict(id=session_id)),
                   dict(type="turn_context", payload=dict(turn_id="turn"))]
        if message:
            records.append(dict(type="response_item", payload=dict(type="message", role="user", content=body)))
        if unknown:
            records.append(dict(type="event_msg", payload=dict(type="unmapped")))
        records.extend(extra)
        self.copy = self.run_dir / "fixture.jsonl"
        write(self.copy, b"".join(dump_row(row).encode() + b"\n" for row in records))
        stat = self.copy.stat()
        unit = dict(schema_version=1, mac="M4", provider="codex", reasons=["cwd"], uncertainty=[],
                    unit_id=condense.native_key("codex", "fixture"),
                    copies=[dict(src=str(self.copy), size=stat.st_size, mtime=stat.st_mtime, uncertainty=[])])
        inventory = write(self.selection / "inventory/domain-units.jsonl", json.dumps(unit).encode() + b"\n")
        wanted = dict(unit=LABEL, events=1, records=len(records), body_bytes=len(body.encode()),
                      kinds={"owner": 1}, flags=flags or [])
        for row in extra:
            payload = row["payload"]
            if row["type"] == "response_item" and payload["type"] == "message" and payload["role"] == "assistant":
                wanted["events"] += 1
                wanted["kinds"]["agent"] = wanted["kinds"].get("agent", 0) + 1
                wanted["body_bytes"] += len(payload["content"].encode())
                continue
            if row["type"] != "response_item" or payload["type"] not in ("function_call", "function_call_output"):
                continue
            call = payload["type"] == "function_call"
            kind = "tool_call" if call else "tool_result"
            wanted["events"] += 1
            wanted["kinds"][kind] = wanted["kinds"].get(kind, 0) + 1
            wanted["body_bytes"] += len(condense.text(payload["arguments" if call else "output"]).encode())
        if wanted_patch:
            wanted.update(wanted_patch)
        scripts = self.pin["scripts"]
        checks = write(self.selection / "checks.json", dict(input_sha256=inventory, rows=[wanted],
                       selector=scripts["condense.py"], decoder=scripts["domain_source.py"]))
        pin = write(self.run_dir / "entry/release-pin.json", self.pin)
        failed = dict(unit=LABEL, events=wanted["events"], receipt=dict(admitted=False, blocked=group))
        rescan = write(self.run_dir / "rescan.json", dict(checks=checks, rows=[failed],
                       gate=scripts["privacy_gate.py"]))
        row = dict(unit=LABEL, status="held", scanner=group, receipt_row_zero_based=0,
                   body_bytes=wanted["body_bytes"])
        self.anchor = write(self.screen, dict(pin_before=pin, pin_after=pin, checks=checks, rescan=rescan,
                                              rows=[row], exit=0))

    def turns(self, bodies, group="widened"):
        records = [dict(type="session_meta", payload=dict(id="fixture"))]
        total = 0
        for index, body in enumerate(bodies):
            records.append(dict(type="turn_context", payload=dict(turn_id=f"turn{index}")))
            records.append(dict(type="response_item", payload=dict(type="message", role="user", content=body)))
            total += len(body.encode())
        self.copy = self.run_dir / "fixture.jsonl"
        write(self.copy, b"".join(json.dumps(row).encode() + b"\n" for row in records))
        stat = self.copy.stat()
        unit = dict(schema_version=1, mac="M4", provider="codex", reasons=["cwd"], uncertainty=[],
                    unit_id=condense.native_key("codex", "fixture"),
                    copies=[dict(src=str(self.copy), size=stat.st_size, mtime=stat.st_mtime, uncertainty=[])])
        inventory = write(self.selection / "inventory/domain-units.jsonl", json.dumps(unit).encode() + b"\n")
        wanted = dict(unit=LABEL, events=len(bodies), records=len(records), body_bytes=total,
                      kinds={"owner": len(bodies)}, flags=[])
        scripts = self.pin["scripts"]
        checks = write(self.selection / "checks.json", dict(input_sha256=inventory, rows=[wanted],
                       selector=scripts["condense.py"], decoder=scripts["domain_source.py"]))
        pin = write(self.run_dir / "entry/release-pin.json", self.pin)
        failed = dict(unit=LABEL, events=wanted["events"], receipt=dict(admitted=False, blocked=group))
        rescan = write(self.run_dir / "rescan.json", dict(checks=checks, rows=[failed],
                       gate=scripts["privacy_gate.py"]))
        row = dict(unit=LABEL, status="held", scanner=group, receipt_row_zero_based=0,
                   body_bytes=wanted["body_bytes"])
        self.anchor = write(self.screen, dict(pin_before=pin, pin_after=pin, checks=checks, rescan=rescan,
                                              rows=[row], exit=0))

    def large_turns(self, middle=None):
        # Two masked turns fit in BOUND; three do not. Six turns therefore pack as three parts.
        text = 116665
        marker = "<redacted:widened>"
        ident = identifier()
        bodies = []
        for index in range(6):
            if middle and index == 2:
                masked = len(marker) + len(middle) - len(ident) if middle.startswith(ident) else len(middle)
                bodies.append(middle + "x" * (text - masked))
            elif index == 0 and not (middle and middle.startswith(ident)):
                bodies.append(ident + "x" * (text - len(marker)))
            else:
                bodies.append("x" * text)
        self.turns(bodies)
        return 6 * (text + 1)

    def invoke(self, reason=None, *, command=(CLI,), forbidden=None, split=False, timeout=30):
        argv = [sys.executable, "-I", "-B", *command, "--root", self.root, "--run", self.run_dir,
                "--selection", self.selection, "--screen", self.screen, "--screen-sha256",
                self.anchor, "--output", self.out, "--unit", LABEL]
        if split:
            argv.append("--split")
        proc = subprocess.run(argv, capture_output=True, timeout=timeout)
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
        self.assertNotIn("part_bytes", proof)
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
def malformed(unit, wanted, proof):
    return dict(project(unit, wanted, proof), stream="")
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

    def test_split_compound_requires(self):
        body = identifier()
        mirror = dict(type="event_msg", payload=dict(
            type="item_completed", item=dict(type="UserMessage", content=[dict(type="Text", text="only-mirror")])))
        cases = (
            ('identities == [unit["unit_id"]]', dict(session_id="other")),
            ("require(events)", dict(message=False)),
            ("not (mirrors - messages)", dict(extra=(mirror,))),
            ('n == wanted["records"]', dict(wanted_patch={"records": 0})),
            ('sum(kinds.values()) == wanted["events"]', dict(wanted_patch={"events": 2})),
            ('dict(kinds) == wanted["kinds"]', dict(wanted_patch={"kinds": {"agent": 1}})),
            ('body_bytes == wanted["body_bytes"]', dict(wanted_patch={"body_bytes": len(body.encode()) + 1})),
        )
        sites = []
        for statement, kwargs in cases:
            with self.subTest(statement=statement):
                self.fixture("widened", body, **kwargs)
                receipt = self.invoke("record")
                self.diagnostic(receipt, "project", "ValueError", "_project",
                                "redact_projection.py", statement)
                sites.append(receipt["at"])
        self.assertEqual(len(sites), len(set(sites)))

    def mirror_hold(self, body, *extra):
        self.fixture("widened", body, extra=extra)
        proof = self.invoke("record", forbidden="canary-")
        self.diagnostic(proof, "project", "ValueError", "_project", "redact_projection.py",
                        "require(not (mirrors - messages))")
        self.assertEqual(proof["at"], "_project:457")
        self.assertEqual(proof["record_type"], "event_msg")
        self.assertNotIn("canary-", json.dumps(proof))
        self.assertFalse(list(self.out.rglob("*")))
        return proof

    def test_agent_prefix_view(self):
        body = "canary-answer done"
        message = agent_message(body)
        owner = identifier()
        self.fixture("widened", owner, extra=[agent_mirror(body), message])
        baseline = self.invoke(forbidden="canary-")
        path = self.out / LABEL / "view.json"
        expected = path.read_bytes()
        path.parent.rename(self.out / "baseline")
        self.fixture("widened", owner, extra=[agent_mirror("canary-answer"), message])
        proof = self.invoke(forbidden="canary-")
        self.assertEqual(proof["accepted_prefix_mirrors"], 1)
        with self.subTest("exact mirror count"):
            self.assertEqual(baseline["accepted_prefix_mirrors"], 0)
        with self.subTest("source record numbers"):
            self.assertEqual([row[3]["native_line"] for row in json.loads(expected)["rows"]], [3, 5])
            self.assertEqual(path.read_bytes(), expected)

    def test_mixed_mirror_shapes(self):
        plain = agent_mirror("canary-a")
        annotated = agent_mirror("canary-a", text_elements=["canary-tag"])
        messages = [agent_message("canary-a"), agent_message("canary-ab")]
        owner = identifier()
        views = []
        for i, copies in enumerate([[annotated, plain], [plain, annotated]]):
            self.fixture("widened", owner, extra=copies + messages)
            self.assertEqual(self.invoke(forbidden="canary-")["accepted_prefix_mirrors"], 1)
            views.append((self.out / LABEL / "view.json").read_bytes())
            (self.out / LABEL).rename(self.run_dir / f"saved{i}")
        self.assertEqual(*views)
        self.mirror_hold(owner, *messages, annotated, annotated)

    def test_agent_prefix_assignment(self):
        # Reserve the exact match, then match the more specific prefix first.
        rows = [agent_mirror("canary-"), agent_mirror("canary-a"), agent_mirror("canary-abc"),
                agent_message("canary-abc"), agent_message("canary-ab"), agent_message("canary-long")]
        self.fixture("widened", identifier(), extra=rows)
        proof = self.invoke(forbidden="canary-")
        self.assertEqual(proof["accepted_prefix_mirrors"], 2)

    def test_agent_prefix_rejections(self):
        body = "canary-answer"
        msg = agent_message(body)
        prefix = agent_mirror("canary-")
        other = dict(type="turn_context", payload=dict(turn_id="canary-other"))
        cases = [
            ("owner", "prefix", [completed(type="UserMessage", content=[dict(text="canary-")])]),
            ("longer", "prefix", [msg, agent_mirror(body + "!")]),
            ("empty", "prefix", [msg, agent_mirror("")]),
            ("blank", "prefix", [agent_message("  " + body), agent_mirror("  ")]),
            ("parts", "prefix", [agent_message("canary-\nanswer!"), agent_mirror("canary-", "answer")]),
            ("elements", "prefix", [msg, agent_mirror("canary-", text_elements=["canary-element"])]),
            ("turn", "no_message_in_turn", [msg, other, prefix]),
            ("role", "no_message_in_turn", [prefix]),
            ("exact first", "prefix", [msg, prefix, agent_mirror(body)]),
        ]
        for name, category, rows in cases:
            with self.subTest(name=name):
                proof = self.mirror_hold(body, *rows)
                account = proof["mirror_mismatches"]
                self.assertEqual(account["total"], 1)
                self.assertEqual(account["entries"][0]["category"], category)
                self.assertEqual(proof["accepted_prefix_mirrors"], 0)

    def test_agent_prefix_remaining_mismatches(self):
        msg = agent_message("canary-answer")
        prefix = agent_mirror("canary-")
        decorated = agent_mirror("canary-", text_elements=["canary-element"])
        for first, second, elements in [(prefix, agent_mirror("canary-a"), False),
                                        (prefix, prefix, False), (decorated, prefix, True),
                                        (prefix, decorated, True)]:
            with self.subTest(first=first, second=second):
                proof = self.mirror_hold("canary-owner", msg, first, second)
                self.assertEqual(proof["mirror_mismatches"], dict(total=1, entries=[
                    dict(role="agent", turn_index=1, excess=1, mirror_chars=7, mirror_parts=1,
                         has_text_elements=elements, category="prefix", message_chars=13)]))
                self.assertEqual(proof["accepted_prefix_mirrors"], 1)

    def test_mirror_categories(self):
        body = "canary-message"
        turn = dict(type="turn_context", payload=dict(turn_id="canary-turn"))
        later = dict(type="event_msg", payload=dict(type="task_started", turn_id="canary-next"))
        agent = dict(type="response_item", payload=dict(type="message", role="assistant", content=body))
        near = "canary-nearer"
        neighbor = dict(type="response_item", payload=dict(type="message", role="user", content=near))
        cases = [
            ("role_swapped", "agent", [turn, agent, later,
                                      dict(type="response_item", payload=dict(
                                          type="message", role="user", content=body))], body, 3, {}),
            ("other_turn", "owner", [turn, later], body, 3, {"turn_delta": -2}),
            ("whitespace_only", "owner", [dict(type="response_item", payload=dict(
                type="message", role="user", content="canary-left   canary-right"))],
             "canary-left\ncanary-right", 1, {}),
            ("prefix", "owner", [], body + "漢", 1, {"message_chars": len(body)}),
            ("same_turn_other_text", "owner", [neighbor], "canary-else", 1, {"message_chars": len(near)}),
            ("duplicate_mirror", "owner", [], body, 1, {}),
            ("no_message_in_turn", "agent", [], "canary-absent", 1, {}),
        ]
        for category, role, preceding, text, index, fields in cases:
            with self.subTest(category=category):
                parts = [dict(type="Text", text=part) for part in text.split("\n")]
                parts[-1]["text_elements"] = ["canary-element"]
                mirror = completed(type="AgentMessage" if role == "agent" else "UserMessage", content=parts)
                copies = 3 if category == "duplicate_mirror" else 1
                proof = self.mirror_hold(body, *preceding, *([mirror] * copies))
                expected = dict(role=role, turn_index=index, mirror_chars=len(text), mirror_parts=len(parts),
                                has_text_elements=True, excess=2 if copies == 3 else 1, category=category, **fields)
                self.assertEqual(proof.get("mirror_mismatches"), dict(total=1, entries=[expected]))

    def test_mirror_cap_and_counts(self):
        mirrors = [completed(type="UserMessage", content=[dict(text="canary-" + "x" * n, text_elements=[])])
                   for n in range(1, 24)]
        proof = self.mirror_hold("canary-message", *mirrors, mirrors[0])
        account = proof.get("mirror_mismatches", {})
        self.assertEqual(account.get("total"), 23)
        self.assertEqual(account["entries"], [
            dict(role="owner", turn_index=1, mirror_chars=len("canary-") + n, mirror_parts=1,
                 has_text_elements=False, excess=2 if n == 1 else 1, category="same_turn_other_text",
                 message_chars=len("canary-message")) for n in range(1, 21)])
        legacy = {k: v for k, v in proof.items() if k != "mirror_mismatches"}
        forged = dict(proof, mirror_mismatches=dict(total=1, entries=[dict(category="canary-untrusted")]))
        result = subprocess.run([sys.executable, "-I", "-B", CLI, "--counts"],
                                input="".join(json.dumps(p) + "\n" for p in [proof, legacy, forged]),
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), {"histogram": {"record": {
            proof["at"]: {"event_msg": 3, "same_turn_other_text": 20}}}})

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

    def paired(self, item, name, args, hits=2):
        # One earlier call consumes exactly one mirror. A repeat still needs its own pair.
        rows = response(name, args, "first") + [completed(id=i, **item) for i in ("one", "two")]
        self.fixture("widened", identifier(), extra=rows)
        proof = self.invoke(forbidden=secret())
        self.assertNotIn("item_type", proof)
        self.assertEqual(sum(proof["after"].values()), 0)
        raw = (self.out / LABEL / "view.json").read_bytes()
        self.assertFalse(secret().encode() in raw)
        view = json.loads(raw)
        ask, call, result, added, output = view["rows"]
        self.assertEqual([row[2] for row in view["rows"]], ["ask", "call", "result", "call", "result"])
        self.assertEqual([row[3]["native_line"] for row in (added, output)], [7, 7])
        self.assertEqual([row[3]["call_id"] for row in (call, result, added, output)], ["c1", "c1", "c2", "c2"])
        texts = [view["prefixes"][view["bodies"][r[4]][0]] for r in (added, output)]
        self.assertEqual(sum(text.count("<redacted:redact-secrets>") for text in texts), hits)
        if hits == 2:
            self.assertTrue(all("<redacted:redact-secrets>" in text for text in texts))

    def test_mcp(self):
        args = dict(text="input", nested=secret())
        self.paired(dict(type="McpToolCall", server="example", tool="find", arguments=args,
                         status="completed", result=dict(content=[dict(type="text", text=secret())])),
                    "mcp__example__find", args)

    def decimal_rows(self):
        proof = self.invoke(forbidden=secret())
        self.assertEqual(sum(proof["after"].values()), 0)
        raw = (self.out / LABEL / "view.json").read_bytes()
        self.assertFalse(secret().encode() in raw)
        view = json.loads(raw)
        return [(r[2], view["prefixes"][view["bodies"][r[4]][0]]) for r in view["rows"][1:]]

    def test_decimal_mcp_result(self):
        # Put exact number literals on disk without passing through binary floats.
        def dump(row):
            return json.dumps(row).replace('"elapsed"', '1.50').replace('"score"', '0.1234567890123456789')

        item = completed(id="m", type="McpToolCall", server="example", tool="find", arguments={},
                         status="completed", duration="elapsed", result=dict(value="score", note=secret()))
        self.fixture("redact-secrets", "ask", extra=[item], dump_row=dump)
        call, result = self.decimal_rows()
        self.assertEqual(call[0], "call")
        self.assertEqual(result, ("result", '{"duration":1.50,"result":{"note":"<redacted:redact-secrets>",'
                                            '"value":0.1234567890123456789},"status":"completed"}'))

    def test_decimal_mcp_mirror(self):
        args = dict(x=1.5, y=1e-7)
        rows = response("mcp__example__find", args, "first")
        rows.append(completed(id="m", type="McpToolCall", server="example", tool="find",
                              arguments=args, status="completed", result={}))
        self.fixture("widened", identifier(), extra=rows)
        self.assertEqual(self.decimal_rows(), [("call", json.dumps(args)), ("result", "first")])

    def test_decimal_scale_is_distinct(self):
        rows = response("mcp__example__find", {}, "first")
        rows[0]["payload"]["arguments"] = '{"x":1.50}'
        rows.append(completed(id="m", type="McpToolCall", server="example", tool="find",
                              arguments=dict(x=1.5), status="completed", result={}))
        self.fixture("widened", identifier(), extra=rows)
        events = self.decimal_rows()
        self.assertEqual([kind for kind, _ in events], ["call", "result", "call", "result"])
        self.assertEqual(events[0][1], '{"x":1.50}')
        self.assertIn('"arguments":{"x":1.5}', events[2][1])

    def test_decimal_dynamic_and_command(self):
        dynamic = completed(id="d", type="DynamicToolCall", tool="lookup", arguments={},
                            status="completed", content_items=[dict(weight=0.25)])
        command = completed(id="c", type="CommandExecution", command="echo ok",
                            aggregated_output="ok", exit_code=0)
        self.fixture("widened", identifier(), extra=[dynamic, command])
        events = self.decimal_rows()
        self.assertEqual([kind for kind, _ in events], ["call", "result", "call", "result"])
        self.assertIn('"content_items":[{"weight":0.25}]', events[1][1])
        self.assertEqual(events[2:], [("call", "echo ok"), ("result", '{"aggregated_output":"ok","exit_code":0}')])

    def test_decimal_structured_output_mirror(self):
        output = [dict(text="response", weight=0.5)]
        rows = response("find", {}, output)
        rows[0]["payload"]["arguments"] = dict(text="input", weight=0.25)
        rows.append(completed(id="r", type="FunctionCallOutput", name="find", output=output))
        self.fixture("widened", identifier(), extra=rows)
        self.assertEqual(self.decimal_rows(), [("call", '{"text":"input","weight":0.25}'),
                                               ("result", '[{"text":"response","weight":0.5}]')])

    def test_decimal_structured_without_text(self):
        rows = response("find", {}, [dict(weight=0.5), dict(text="response")])
        rows[0]["payload"]["arguments"] = dict(weight=0.25)
        self.fixture("widened", identifier(), extra=rows)
        self.assertEqual(self.decimal_rows(), [("call", '{"weight":0.25}'),
                                               ("result", '[{"weight":0.5},{"text":"response"}]')])

    def test_projection_encoding_parity(self):
        values = [None, False, True, 1, -2, 0.0, 1e-7, 'א\n"\\', [], {}, {"z": [1, "漢"], "a": {}}]
        for value in [*values, values, {"items": values}]:
            self.assertEqual(redact_projection.encode(value), view_pack.encode(value))

    def test_whole_link_wraps(self):
        rules = redact_view.Rules({name: self.root / (redact_view.EXTRA if name == "shapes"
                                  else redact_view.CORE) / (name + ".py")
                                  for name in ("shapes", "redact-secrets", "redact-email")})
        for kind, pos, text in whole_link_wraps():
            with self.subTest(kind=kind, pos=pos):
                masked = rules.mask(text, dict.fromkeys(redact_view.CLASSES, 0))
                self.assertFalse("s" * 6 in masked)
                self.assertTrue(masked.endswith("<redacted:widened>"))
        for text in wrap_controls():
            self.assertEqual(rules.mask(text, dict.fromkeys(redact_view.CLASSES, 0)), text)
        _, link = next(attachment_cases())
        self.assertFalse("s" * 6 in rules.mask(link.replace(".", "\n."),
                                            dict.fromkeys(redact_view.CLASSES, 0)))

    def test_attachment_round2_mask(self):
        for label, text, suffix in attachment_round2_cases():
            with self.subTest(case=label):
                self.out = self.run_dir / ("round2-" + label)
                self.out.mkdir(mode=0o700)
                self.fixture("widened", text)
                proof = self.invoke()
                self.assertEqual(sum(proof["after"].values()), 0)
                published = json.loads((self.out / LABEL / "view.json").read_text())
                content = "".join(published["prefixes"])
                self.assertFalse("Z" * 9 in content)
                self.assertTrue(content.endswith(suffix))
                if label == "second-link":
                    self.assertEqual(proof["before"]["widened"], 2)

    def test_attachment_review_cases_mask(self):
        for label, text in attachment_cases():
            with self.subTest(case=label):
                self.out = self.run_dir / ("review-" + label)
                self.out.mkdir(mode=0o700)
                self.fixture("widened", text)
                proof = self.invoke()
                self.assertEqual(sum(proof["after"].values()), 0)
                published = json.loads((self.out / LABEL / "view.json").read_text())
                content = "".join(published["prefixes"])
                self.assertFalse("s" * 43 in content)
                if label == "next-line":
                    self.assertIn("ordinary next line stays", content)

    def test_attachment_links_publish_masked(self):
        token = "a" * 256 + "." + "b" * 44
        path = "/api/attachments/upload/"
        cases = [path + token, "https://localhost" + path + token,
                 (path + token).replace("/", "\\/"), path + token + "\n",
                 path + token + " " + path + token,
                 path + "a" * 100 + identifier() + "a" * 120 + "." + "b" * 44]
        for number, text in enumerate(cases):
            with self.subTest(case=number):
                self.out = self.run_dir / f"private-{number}"
                self.out.mkdir(mode=0o700)
                self.fixture("widened", text)
                proof = self.invoke()
                self.assertGreater(proof["before"]["widened"], 0)
                self.assertEqual(sum(proof["after"].values()), 0)
                published = (self.out / LABEL / "view.json").read_text()
                self.assertFalse("a" * 100 in published)
                self.assertFalse("b" * 44 in published)

    def test_plain_attachment_paths_unchanged(self):
        text = "/api/attachments/upload/ userdata/attachments/example"
        rules = redact_view.Rules({name: self.root / (redact_view.EXTRA if name == "shapes"
                                  else redact_view.CORE) / (name + ".py")
                                  for name in ("shapes", "redact-secrets", "redact-email")})
        self.assertEqual(rules.mask(text, dict.fromkeys(redact_view.CLASSES, 0)), text)

    def test_dynamic(self):
        args = dict(q=secret())
        self.paired(dict(type="DynamicToolCall", tool="lookup", arguments=args, status="completed",
                         content_items=[dict(type="inputText", text=secret())], success=True), "lookup", args)

    def test_collab(self):
        args = dict(prompt=secret(), sender_thread_id="s", receiver_thread_ids=["r"])
        self.paired(dict(type="CollabAgentToolCall", tool="spawn_agent", status="completed",
                         agents_states={"r": dict(completed=secret())}, **args), "spawn_agent", args)

    def test_web(self):
        args = dict(query=secret(), action=dict(type="search"))
        self.paired(dict(type="WebSearch", **args, results=[dict(title=secret())]), "web_search", args)

    def test_extension_web(self):
        args = dict(query=secret(), action=None)
        self.paired(dict(type="Extension", kind="web.search", **args, results=[secret()]), "web.search", args)

    def test_image_view(self):
        args = dict(path="/" + secret())
        self.paired(dict(type="ImageView", **args), "view_image", args, hits=1)

    def test_image_generation(self):
        args = dict(revised_prompt=secret())
        self.paired(dict(type="ImageGeneration", status="completed", **args, saved_path="/" + secret(),
                         result=""), "image_generation", args)

    def test_extension_image(self):
        args = dict(revisedPrompt=secret())
        self.paired(dict(type="Extension", kind="image_gen.generation", status="completed",
                         **args, fileId=secret()), "image_gen.generation", args)

    def test_extension_sleep(self):
        args = dict(durationMs=1000)
        self.paired(dict(type="Extension", kind="clock.sleep", **args), "clock.sleep", args, hits=0)

    def held(self, expected, **item):
        self.fixture("widened", identifier(), extra=[completed(**item)])
        proof = self.invoke("record", forbidden=secret())
        self.assertEqual(proof.get("item_type"), expected)

    def skipped(self, **item):
        self.held(item["type"], **item, extra=secret())
        self.fixture("widened", identifier(), extra=[completed(**item)])
        self.invoke()
        self.assertEqual(len(json.loads((self.out / LABEL / "view.json").read_bytes())["rows"]), 1)

    def test_compaction(self):
        self.skipped(type="ContextCompaction", id="one")

    def test_activity(self):
        self.skipped(type="SubAgentActivity", id="one", kind="started", agent_thread_id="agent",
                     agent_path="/root/example", model=None, reasoning_effort=None)

    def test_reasoning_keys(self):
        self.skipped(type="Reasoning", id="one", summary_text=[], raw_content=[])

    def test_error_item(self):
        self.held("Error", type="Error", id="e", message=secret())

    def test_unknown_item(self):
        for kind in (secret(), ["Error"], None, "McpToolCall "):
            self.held("other", type=kind, id="e")

    def test_incomplete_items(self):
        for item in (dict(type="FileChange", changes={}), dict(type="Plan", text=secret()),
                     dict(type="Extension", kind=secret()), dict(type="ImageGeneration", result="cG5n",
                     status="completed"), dict(type="DynamicToolCall", status="in_progress", tool="lookup",
                     arguments={}), dict(type="McpToolCall", server="s", tool="lookup", arguments={},
                     status="completed", result={"content": [{"type": "image", "data": "cG5n"}]})):
            with self.subTest(kind=item["type"]):
                self.held(item["type"], id="e", **item)

    def test_function_output_mirror(self):
        item = dict(type="FunctionCallOutput", id="r", name="find", output=secret())
        self.held("FunctionCallOutput", **item)
        self.fixture("redact-secrets", "ask", extra=response("find", {}, secret()) + [completed(**item)])
        self.assertEqual(self.invoke()["before"]["redact-secrets"], 1)

    def test_native_web_mirror(self):
        action = dict(type="search", query=secret())
        native = dict(type="response_item", payload=dict(type="web_search_call", action=action, status="completed"))
        self.fixture("widened", identifier(), extra=[native])
        self.invoke("record")
        self.fixture("redact-secrets", "ask", extra=[native, completed(type="WebSearch", id="w",
                     action=action, query=secret(), results=[secret()])])
        self.assertEqual(self.invoke()["before"]["redact-secrets"], 3)

    def test_missing_response_result(self):
        call = response("lookup", {}, "absent")[0]
        item = completed(id="d", type="DynamicToolCall", tool="lookup", arguments={}, status="completed",
                         content_items=[], success=True)
        self.fixture("widened", identifier(), extra=[call, item])
        self.assertNotIn("item_type", self.invoke("record"))

    def test_structured_mirror_keeps_sibling_fields(self):
        args = dict(text="request", nested=secret())
        output = [dict(text="response", nested=secret())]
        rows = response("lookup", args, output)
        rows[0]["payload"]["arguments"] = args
        rows.append(completed(id="d", type="DynamicToolCall", tool="lookup", arguments=args,
                              status="completed", content_items=output, success=True))
        self.fixture("redact-secrets", "ask", extra=rows)
        proof = self.invoke(forbidden=secret())
        self.assertEqual(proof["before"]["redact-secrets"], 2)
        self.assertEqual(sum(proof["after"].values()), 0)

    def test_native_image_mirror(self):
        fields = dict(status="completed", result="", revised_prompt=secret())
        native = dict(type="response_item", payload=dict(type="image_generation_call", **fields))
        self.fixture("widened", identifier(), extra=[native])
        self.invoke("record")
        self.fixture("widened", identifier(), extra=[native, completed(type="ImageGeneration", id="i",
                     **dict(fields, status="failed"))])
        self.invoke("record")
        self.fixture("redact-secrets", "ask", extra=[native, completed(type="ImageGeneration", id="i", **fields)])
        self.assertEqual(self.invoke()["before"]["redact-secrets"], 1)

    def test_unmapped_native_field(self):
        action = dict(type="search", query="example")
        native = dict(type="response_item", payload=dict(type="web_search_call", action=action, extra=secret()))
        self.fixture("widened", identifier(), extra=[native, completed(type="WebSearch", id="w",
                     action=action, query="example")])
        self.invoke("record", forbidden=secret())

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

    def unknown_item_hold(self):
        kind = "ZedUnknownItem"
        self.fixture("widened", identifier(), extra=[completed(type=kind, id="e")])
        proof = self.invoke("record")
        self.assertNotIn(kind, json.dumps(proof))
        return proof

    def mcp_status_hold(self):
        self.fixture("widened", identifier(), extra=[completed(
            type="McpToolCall", id="e", server="srv", tool="find", arguments={}, status="nope")])
        return self.invoke("record")

    def user_call_hold(self):
        marker = "call-marker-9"
        self.fixture("widened", identifier(), extra=[dict(
            type="response_item", payload=dict(type="additional_tools", role="user", call_id=marker))])
        proof = self.invoke("record")
        self.assertNotIn(marker, json.dumps(proof))
        return proof

    def test_unknown_completed_item_is_other(self):
        proof = self.unknown_item_hold()
        self.assertEqual(proof["item_type"], "other")
        self.assertEqual(proof["record_type"], "event_msg")
        self.diagnostic(proof, "project", "ValueError", "completed_action", "redact_projection.py",
                        'raise ValueError("unsupported completed item")')

    def test_mcp_bad_status_names_validator(self):
        proof = self.mcp_status_hold()
        self.assertEqual(proof["item_type"], "McpToolCall")
        self.diagnostic(proof, "project", "ValueError", "completed_action", "redact_projection.py",
                        'item["status"] == "completed" and isinstance(item.get("result"), dict)')
        self.assertEqual(proof["record_type"], "event_msg")

    def test_response_item_user_call_names_project(self):
        proof = self.user_call_hold()
        self.assertNotIn("item_type", proof)
        self.diagnostic(proof, "project", "ValueError", "_project", "redact_projection.py",
                        'p.get("role") != "user"')
        self.assertEqual(proof["record_type"], "response_item")

    def test_hold_histogram(self):
        unknown, mcp, step = self.unknown_item_hold(), self.mcp_status_hold(), self.user_call_hold()
        rows = [unknown, mcp, step, unknown, {"exit": 0, "unit": "U9999", "at": unknown["at"]}]
        result = subprocess.run([sys.executable, "-I", "-B", CLI, "--counts"],
                                input=b"".join(json.dumps(row).encode() + b"\n" for row in rows),
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn(b"U0001", result.stdout)
        self.assertNotIn(b"ZedUnknownItem", result.stdout)
        self.assertNotIn(b"U9999", result.stdout)
        self.assertEqual(json.loads(result.stdout), {"histogram": {"record": {
            unknown["at"]: {"other": 2}, mcp["at"]: {"McpToolCall": 1},
            step["at"]: {"response_item": 1}}}})
    def published_body_bytes(self, directory):
        view = json.loads((directory / "view.json").read_bytes())
        texts = []
        for number, body in enumerate(view["bodies"]):
            prefix, pieces = body
            data = bytearray(view["prefixes"][prefix], "utf-8")
            for _piece in pieces:
                data.extend((directory / f"{number}-{len(data)}.txt").read_bytes())
            texts.append(bytes(data).decode())
        return sum(len((texts[row[4]] + "\n").encode()) for row in view["rows"])

    def assert_no_parts(self):
        self.assertFalse((self.out / LABEL).exists())
        self.assertFalse(any(path.name.startswith("part-") for path in self.out.rglob("*")))

    def test_split_large_unit(self):
        total = self.large_turns()
        held = self.invoke("size")
        self.assertEqual((held["bound"], held["bytes"]), (redact_view.BOUND, total))
        self.assertGreater(total, 650_000)
        self.assertLess(total, 750_000)
        proof = self.invoke(split=True, timeout=120)
        self.assertEqual(proof["parts"], 3)
        self.assertEqual(len(proof["part_bytes"]), 3)
        self.assertEqual(sum(proof["part_bytes"]), proof["bytes"])
        self.assertTrue(all(isinstance(n, int) and n <= redact_view.BOUND for n in proof["part_bytes"]))
        dest = self.out / LABEL
        self.assertEqual(sorted(path.name for path in dest.iterdir()),
                         ["part-1-of-3", "part-2-of-3", "part-3-of-3", "parts.json"])
        self.assertEqual(dest.stat().st_mode & 0o777, 0o700)
        self.assertEqual((dest / "parts.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(proof["sha256"], privacy_gate.digest((dest / "parts.json").read_bytes()))
        manifest = json.loads((dest / "parts.json").read_bytes())
        rows = []
        previous = 0
        for index, entry in enumerate(manifest["parts"], 1):
            directory = dest / f"part-{index}-of-{proof['parts']}"
            view_bytes = (directory / "view.json").stat().st_size
            self.assertEqual(entry["part"], index)
            self.assertEqual(entry["of"], 3)
            self.assertEqual(entry["first"], previous + 1)
            self.assertEqual((entry["bytes"], proof["part_bytes"][index - 1]), (view_bytes, view_bytes))
            self.assertLessEqual(view_bytes, redact_view.BOUND)
            self.assertLessEqual(self.published_body_bytes(directory), redact_view.BOUND)
            self.assertEqual(entry["digest"], privacy_gate.digest((directory / "view.json").read_bytes()))
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            self.assertEqual((directory / "view.json").stat().st_mode & 0o777, 0o600)
            part_rows = [row[0] for row in json.loads((directory / "view.json").read_bytes())["rows"]]
            self.assertEqual(part_rows, list(range(entry["first"], entry["last"] + 1)))
            rows.extend(part_rows)
            previous = entry["last"]
        self.assertEqual(rows, list(range(1, previous + 1)))
        self.assertEqual(len(rows), len(set(rows)))
        self.assertNotIn("x" * 40, json.dumps(proof))

    def test_plan_cuts_one_turn_at_event_boundaries(self):
        # One turn whose bodies exceed the bound is cut between events, not dropped.
        text = 1800
        events = []
        for number in range(1, 4):
            body = chr(96 + number) * text
            events.append(dict(row=number, id=f"e{number}", text=body, kind="ask", role="user",
                               turn_id="t1", native_line=number, channel="response_item",
                               size_bytes=len(body.encode()),
                               provenance=dict(actor="unknown", delivery="mixed")))
        source = dict(stream="unit", revision="masked-v1", first=1, last=3,
                      last_complete="e3", events=events)
        old = redact_view.BOUND
        redact_view.BOUND = 5000
        try:
            with tempfile.TemporaryDirectory() as tmp:
                ranges = redact_view.plan_ranges(source, Path(tmp))
        finally:
            redact_view.BOUND = old
        self.assertEqual(ranges, [(0, 2), (2, 3)])

    def test_split_single_event_holds(self):
        marker = "<redacted:widened>"
        self.fixture("widened", identifier() + "y" * (redact_view.BOUND - len(marker)))
        proof = self.invoke("size", split=True)
        self.assertEqual(proof["bound"], redact_view.BOUND)
        self.assertGreater(proof["bytes"], proof["bound"])
        self.assert_no_parts()

    def test_split_residual_in_second_part(self):
        prefix = identifier() + "pwd" + "=" + "made" + "up"
        self.large_turns(prefix)
        proof = self.invoke("residual", split=True, forbidden="made" + "up")
        self.assertEqual(proof["after"]["cred-shapes"], 1)
        self.assert_no_parts()

    def test_split_second_part_gate_publishes_nothing(self):
        self.large_turns("history-only")
        self.invoke("gate", split=True, timeout=120)
        self.assert_no_parts()


if __name__ == "__main__":
    from test_privacy_gate import run_parallel
    run_parallel(RedactView) if sys.argv[1:] == ["-v"] else unittest.main()
