"""Run the gate as a CLI against isolated, synthetic scanner processes."""

import base64
from concurrent.futures import ProcessPoolExecutor
import hashlib
import io
import json
import os
import runpy
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from env_redact import RedactedEnv


CLI = Path(__file__).resolve().parents[1] / "privacy_gate.py"


def attachment_cases():
    claims = dict(type="file", name="a", mimeType="", sizeBytes=1,
                  attachmentId="synthetic", expiresAt=1, nonce="")
    raw = json.dumps(claims, separators=(",", ":"))
    claims["nonce"] = "x" * (181 - len(raw))
    payload = base64.urlsafe_b64encode(json.dumps(claims, separators=(",", ":")).encode()).decode().rstrip("=")
    token = payload + "." + "s" * 43
    assert len(token) == 286
    path = "/api/attachments/upload/"
    yield "short", path + token
    for n in (1, 2, 3, 7):
        yield f"slash-{n}", path.replace("/", "\\" * n + "/") + token
    yield "percent", path.replace("/", "%2F") + token
    yield "unicode", path.replace("/", "\\u002f") + token
    yield "upper", path.upper() + token
    for label, separator in (("lf", "\n"), ("crlf", "\r\n"),
                             ("escaped", "\\n"), ("escaped-seven", "\\" * 7 + "n"),
                             ("marker", "<redacted:widened>")):
        yield label, path + token[:150] + separator + token[150:]
    yield "next-line", path + token + "\nordinary next line stays"


def attachment_round2_cases():
    link = "/api/attachments/upload/" + "Q" * 243 + "." + "Z" * 43
    for label, suffix in (("stop", "."), ("ellipsis", "..."), ("extension", ".png"),
                          ("dotted-line", "\nsome_module.test_case_name_long"),
                          ("plain-line", "\n" + "w" * 30)):
        yield label, link + suffix, suffix
    yield "short-tail", link[:-10] + "\n" + link[-10:], ""
    token = link.rsplit("/", 1)[1]
    yield "many-breaks", "/api/attachments/upload/" + "\n".join(token[i:i+28] for i in range(0, len(token), 28)), ""
    yield "second-link", link + "\n" + link, ""


def whole_link_wraps():
    _, link = next(attachment_cases())
    for kind, brk in enumerate(("\n", "\r\n", "\\n", "\\r\\n", "\n    ",
                               " \t|\n|\t ", " │\n│ ", " \\u2502\n\\u2502 ", "\n\n", "\\n\\n",
                               "\n    \n    ", " |\n| |\n| ")):
        for pos in range(1, len(link)):
            yield kind, pos, link[:pos] + brk + link[pos:]


def wrap_controls():
    return ["/api/attachments/upload/" + "a" * 60 + "." + "b" * 20,
            "POST /api/attachments/upload/\n    def handler_name_long_enough(request):\n        return x",
            "| /api/attachments/upload/ |\n| uploads a file | yes |\n| other.route | no |"]


def run_case(case):
    log = io.StringIO()
    result = unittest.TextTestRunner(log, verbosity=2).run(unittest.TestSuite([case]))
    return result.testsRun == 1 and result.wasSuccessful() and not (result.skipped or result.expectedFailures), log.getvalue()


def run_parallel(tests):
    """Ratchet rows: four cases at a time. A crashed worker raises; a skipped or expected-failure case fails."""
    with ProcessPoolExecutor(4) as pool:
        done = list(pool.map(run_case, unittest.defaultTestLoader.loadTestsFromTestCase(tests)))
    print("".join(log for _, log in done), f"{sum(ok for ok, _ in done)} of {len(done)} cases passed")
    sys.exit(not done or not all(ok for ok, _ in done))


class PrivacyGateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.tools = self.root / "tools"
        self.tools.mkdir()
        self.index = self.root / "index.json"
        self.index.write_text(json.dumps({"global": ["a" * 64], "scoped": {}}))
        self.first = self.root / "one"
        self.first.write_text("garden\n")
        self.second = self.root / "two"
        self.second.write_text("rain\n")
        self.args = [sys.executable, str(CLI), "--root", str(self.root),
                     "--tools", "tools", "--extra-tools", "tools",
                     "--index", "index.json", "--audience", "local-test",
                     str(self.first), str(self.second)]
        residuals = dict.fromkeys(["split-tail", "split-head", "your-prefix", "deep-json"], 0)
        self.clean = {
            "redact-secrets": "total 0 mode scan",
            "redact-gaps": dict(mode="count", files_scanned=2, files_with_hits=0,
                                totals=dict.fromkeys(["url-cred", "bare-secret", "livekit-alpha",
                                                      "jwt-short", "cli-flag"], 0), total=0),
            "livekit-ids": dict(mode="count", files_with_hits=0, ids_total=0,
                                ids_distinct=0, secret_mentions=0),
            "redact-email": dict(mode="count", files_scanned=2, files_with_hits=0,
                                 total=0, distinct=0),
            "residual-count": dict(chunks_scanned=2, matches=residuals,
                                   chunks_with_matches=residuals, split_pairs_chunks=0),
            "shapes": dict(mode="count", shapes=0, files=2, by_shape={}, hits={}),
            "hotvals": dict(hot_values=0, files_with_hits=0, by_kind={}),
        }
        for name, report in self.clean.items():
            self.scanner(name, report)

    def scanner(self, name, report, after=""):
        mode = ["scan" if name == "redact-secrets" else "count"]
        if name == "residual-count":
            mode = []
        if name == "hotvals":
            mode.append(str(self.index))
        if isinstance(report, dict):
            report = repr(report) if name == "residual-count" else json.dumps(report)
        (self.tools / (name + ".py")).write_text(
            "import sys\n"
            f"assert sys.argv[1:] == {mode + [str(self.first), str(self.second)]!r}\n"
            "assert sys.flags.isolated\n"
            f"print({report!r})\n{after}\n")

    def invoke(self, blocked=None, **kwargs):
        if "env" in kwargs:
            kwargs["env"] = RedactedEnv(kwargs["env"])
        result = subprocess.run(self.args, text=True, capture_output=True, timeout=15, **kwargs)
        self.assertEqual(result.returncode, 2 if blocked else 0)
        self.assertEqual(result.stderr, "")
        self.assertNotIn(str(self.root), result.stdout)
        self.assertNotIn("private-sentinel", result.stdout)
        data = json.loads(result.stdout)
        if blocked:
            self.assertEqual(data, {"admitted": False, "blocked": blocked})
        return data

    def test_long_space_runs(self):
        code = ("import runpy,sys; g=runpy.run_path(sys.argv[1]); "
                "data=(b'/api'+b' '*200+b'X')*50000; "
                "assert not list(g['attachment_spans'](data)); "
                "unit=b'/api/attachments/upload/'+(b'a\\n'+b' '*200)*400; "
                "assert not list(g['attachment_spans'](unit*25))")
        # A pattern that can split a run of spaces in two ways needs minutes. Loaded CI
        # machines took 3.6 to more than 5 seconds for the good one.
        subprocess.run([sys.executable, "-c", code, str(CLI)], check=True,
                       capture_output=True, timeout=30)

    def test_whole_link_wraps(self):
        spans = runpy.run_path(str(CLI))["attachment_spans"]
        for kind, pos, text in whole_link_wraps():
            with self.subTest(kind=kind, pos=pos):
                self.assertEqual([b for _, b in spans(text.encode())], [len(text.encode())])
        for text in wrap_controls():
            self.assertFalse(list(spans(text.encode())))

    def test_break_before_dot(self):
        _, link = next(attachment_cases())
        self.first.write_text(link.replace(".", "\n."))
        self.invoke("widened")

    def test_attachment_round2_block(self):
        for label, text, _ in attachment_round2_cases():
            with self.subTest(case=label):
                self.first.write_text(text)
                self.invoke("widened")

    def test_attachment_review_cases_block(self):
        for label, text in attachment_cases():
            with self.subTest(case=label):
                self.first.write_text(text)
                self.invoke("widened")

    def test_attachment_links_block(self):
        token = "a" * 256 + "." + "b" * 44
        path = "/api/attachments/upload/"
        cases = [path + token, "https://localhost" + path + token,
                 (path + token).replace("/", "\\/"), path + token + "\n",
                 path + token + " " + path + token]
        for number, text in enumerate(cases):
            with self.subTest(case=number):
                self.first.write_text(text)
                self.invoke("widened")

    def test_plain_attachment_paths_admit(self):
        self.first.write_text("/api/attachments/upload/ userdata/attachments/example")
        self.invoke()

    def test_complete_clean_receipt(self):
        data = self.invoke()
        self.assertTrue(data["admitted"])
        self.assertEqual(set(data["groups"]), set(self.clean) | {"aiza", "widened"})
        self.assertEqual(data["files"], [{"sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                                         for p in (self.first, self.second)])
        self.assertEqual(data["audience"], "local-test")
        self.assertEqual(data["groups"]["widened"],
                         dict(matches=0, exit=1, files=2, path="/usr/bin/grep"))
        self.assertEqual(data["versions"]["grep"],
                         hashlib.sha256(Path("/usr/bin/grep").read_bytes()).hexdigest())
        self.assertEqual(data["index"], {"path": "index.json", "bytes": self.index.stat().st_size})
        self.assertEqual(data["versions"]["index"], hashlib.sha256(self.index.read_bytes()).hexdigest())
        for name in self.clean:
            code = (self.tools / (name + ".py")).read_bytes()
            self.assertEqual(data["versions"][name], hashlib.sha256(code).hexdigest())

    def test_missing_scanner(self):
        (self.tools / "shapes.py").unlink()
        self.invoke("shapes")

    def test_missing_or_empty_index(self):
        self.index.unlink()
        self.invoke("hotvals")
        self.index.touch()
        self.invoke("hotvals")
        for value in ({}, [], {"global": [], "scoped": {}}, {"global": [""], "scoped": {}}):
            self.index.write_text(json.dumps(value))
            self.invoke("hotvals")
        self.index.write_text(json.dumps({"global": [], "scoped": {"b" * 64: 3}}))
        self.assertTrue(self.invoke()["admitted"])

    def test_empty_input_blocks_the_whole_batch(self):
        for value in ("", " \t\n", "\u2003"):
            with self.subTest(length=len(value)):
                self.second.write_text(value)
                self.invoke("inputs")

    def test_invisible_only_input_blocks_the_whole_batch(self):
        invisible = "\ufeff\u200b\u200c\u200d\u2060"
        for value in (*invisible, " \t".join(invisible) + "\n"):
            with self.subTest(value=ascii(value)):
                self.second.write_text(value)
                self.invoke("inputs")
        self.second.write_text("\ufeffgarden\u200brain")
        expected = hashlib.sha256(self.second.read_bytes()).hexdigest()
        self.assertEqual(self.invoke()["files"][1]["sha256"], expected)

    def test_invalid_input(self):
        for value in (b"\x00", b"\xff"):
            self.second.write_bytes(value)
            self.invoke("inputs")
        self.second.unlink()
        self.invoke("inputs")
        self.second.mkdir()
        self.invoke("inputs")

    def test_refused_audiences(self):
        for audience in ("", "private-sentinel", "Reader", "lead "):
            with self.subTest(audience=audience):
                self.args[self.args.index("--audience") + 1] = audience
                self.invoke("audience")

    def test_permitted_audiences(self):
        for audience in ("lead", "reader", "judge", "council", "owner-page", "export", "local-test"):
            with self.subTest(audience=audience):
                self.args[self.args.index("--audience") + 1] = audience
                self.assertEqual(self.invoke()["audience"], audience)

    def test_incomplete_or_inconsistent_counts(self):
        clean = self.clean["redact-gaps"]
        for bad in (dict(clean, totals={}), dict(clean, files_scanned=1),
                    dict(clean, total=False), dict(clean, total=0.0),
                    dict(clean, totals={**clean["totals"], "cli-flag": 1}),
                    dict(clean, unexpected=0), '{"total":0',
                    '{"total":1,' + json.dumps(clean)[1:]):
            with self.subTest(case=bad):
                self.scanner("redact-gaps", bad)
                self.invoke("redact-gaps")

    def test_residual_summary_consumes_the_whole_line(self):
        clean = repr(self.clean["residual-count"])
        for bad in (clean + " # private-sentinel", "{'chunks_scanned': 1," + clean[1:]):
            with self.subTest(case=bad):
                self.scanner("residual-count", bad)
                self.invoke("residual-count")

    def test_scan_failure_is_never_final_grep_no_match(self):
        self.scanner("redact-secrets", "total 1 mode scan")
        self.invoke("redact-secrets")
        for after in ("sys.exit(1)", "print('private-sentinel', file=sys.stderr)",
                      "print('private-sentinel')"):
            self.scanner("redact-secrets", self.clean["redact-secrets"], after)
            self.invoke("redact-secrets")

    def test_nonzero_subcounts(self):
        for name, field in (("livekit-ids", "secret_mentions"), ("redact-email", "distinct"),
                            ("residual-count", "split_pairs_chunks"), ("shapes", "shapes"),
                            ("hotvals", "files_with_hits")):
            with self.subTest(scanner=name):
                self.scanner(name, {**self.clean[name], field: 1})
                self.invoke(name)
                self.scanner(name, self.clean[name])

    def test_synthetic_shapes(self):
        self.second.write_text("AI" + "za" + "Z" * 35)
        self.invoke("aiza")
        for value in ("-".join("a" * n for n in (8, 4, 4, 4, 12)), "sk_" + "live_" + "z" * 8,
                      "xo" + "xb-" + "a" * 8, "gl" + "pat-" + "a"):
            self.second.write_text(value)
            self.invoke("widened")

    def test_widened_scan_separates_files(self):
        self.first.write_text("a" * 8 + "-")
        self.second.write_text("-".join("a" * n for n in (4, 4, 4, 12)))
        self.assertTrue(self.invoke()["admitted"])

    def test_path_cannot_replace_grep(self):
        grep = self.root / "grep"
        grep.write_text("#!/bin/sh\necho 0\nexit 1\n")
        grep.chmod(0o700)
        self.second.write_text("-".join("a" * n for n in (8, 4, 4, 4, 12)))
        self.invoke("widened", env={**os.environ, "PATH": str(self.root)})

    def test_grep_options_cannot_hide_an_embedded_shape(self):
        shape = "-".join("a" * n for n in (8, 4, 4, 4, 12))
        self.second.write_text(f"synthetic {shape} inside a sentence\n")
        self.invoke("widened", env={**os.environ, "GREP_OPTIONS": "-x"})

    def override_for_test(self, assignment):
        # Exercise the actual subprocess handling without a production override flag.
        self.args[1:2] = ["-c", (
            f"import sys; sys.path.insert(0, {str(CLI.parent)!r}); "
            f"import privacy_gate as gate; {assignment}; sys.exit(gate.main())"
        )]

    def test_grep_must_confirm_no_matches(self):
        grep = self.root / "grep"
        self.override_for_test(f"gate.GREP = gate.Path({str(grep)!r})")
        for status, number in [(0, 0), (1, 2), (2, 0), (1, "invalid")]:
            grep.write_text(f"#!/bin/sh\necho {number}\nexit {status}\n")
            grep.chmod(0o700)
            self.invoke("widened")

    def test_changed_grep_blocks_an_otherwise_clean_result(self):
        grep = self.root / "grep"
        grep.write_text('#!/bin/sh\necho "# modified" >> "$0"\necho 0\nexit 1\n')
        grep.chmod(0o700)
        self.override_for_test(f"gate.GREP = gate.Path({str(grep)!r})")
        self.invoke("widened")
        self.assertTrue(grep.read_text().endswith("# modified\n"))

    def test_scanner_timeout(self):
        self.scanner("redact-secrets", self.clean["redact-secrets"], "import time; time.sleep(5)")
        self.override_for_test("gate.TIMEOUT = 0.1")
        self.invoke("redact-secrets")

    def test_changed_scanner(self):
        self.scanner("redact-secrets", self.clean["redact-secrets"],
                     "open(__file__, 'a').write('# modified')")
        self.invoke("redact-secrets")
        self.assertTrue((self.tools / "redact-secrets.py").read_text().endswith("# modified"))

    def test_changed_index(self):
        self.scanner("hotvals", self.clean["hotvals"],
                     "open(sys.argv[2], 'a').write(' ')")
        self.invoke("hotvals")

    def test_changed_input_never_gets_receipt(self):
        self.scanner("hotvals", self.clean["hotvals"],
                     "open(sys.argv[-1], 'w').write('changed')")
        self.invoke("inputs")
