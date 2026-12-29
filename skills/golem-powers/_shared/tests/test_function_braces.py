"""Function body scan costs and output fingerprints from the original scans."""

import hashlib
import itertools
import json
from pathlib import Path
import sys
import unittest


_SHARED = str(Path(__file__).resolve().parents[1])
sys.path.insert(0, _SHARED)
try:
    import shell_parse
finally:
    sys.path.remove(_SHARED)

masks = shell_parse._impl_module("masks")
state = shell_parse._impl_module("expansion_state")


def definitions(unit):
    return state.collect_line_definitions(
        unit, state.initial_state(None), lambda *_: True
    )


def steps(function, *args, include=()):
    # Count line events in the scan and its brace index, excluding other
    # parsing work such as recovering the original spelling of a body.
    count = 0

    def trace(frame, event, arg):
        nonlocal count
        if frame.f_code != function.__code__ and frame.f_code.co_name not in ("_brace_ends", *include):
            return None
        if event == "line":
            count += 1
        return trace

    previous = sys.gettrace()
    sys.settrace(trace)
    try:
        function(*args)
    finally:
        sys.settrace(previous)
    return count


def fingerprint(render):
    digest = hashlib.sha256()
    pieces = ("f() { ", "; function g { ", "\nh() { ", "{ ", "} ", "'}' ", "x\r\n")
    for parts in itertools.product(pieces, repeat=4):
        result = render("".join(parts))
        digest.update(json.dumps(result).encode() + b"\n")
    return digest.hexdigest()


class FunctionBraces(unittest.TestCase):
    def test_incomplete_substitution_search_is_linear(self):
        for scan in (shell_parse._executable_subcommands, shell_parse._structure.mask_quoted_braces):
            small, large = (
                steps(scan, "$(" * n, include=("_dollar_substitution",))
                for n in (100, 200)
            )
            self.assertTrue(small > 0 and large <= 2.2 * small, (scan, small, large))

    def test_closed_child_of_incomplete_substitution_is_preserved(self):
        text = "$(echo $(echo {})"
        self.assertEqual(shell_parse._structure.mask_quoted_braces(text), "$(echo $(echo __)")
        self.assertEqual(shell_parse._executable_subcommands(text), [("echo {}", 0, 0, True)])

    def test_unclosed_position_search_is_linear(self):
        small, large = (
            steps(shell_parse._command_position_flags, ["f", "(", ")", "{", ";"] * n)
            for n in (100, 200)
        )
        self.assertTrue(small > 0 and large <= 2.2 * small, (small, large))

    def test_nested_function_check_is_linear(self):
        small, large = (
            steps(shell_parse._structure.has_unclosed_function_definition,
                  "f() { ; " * n + "} " * n)
            for n in (100, 200)
        )
        self.assertTrue(small > 0 and large <= 2.2 * small, (small, large))

    def test_raw_body_search_is_linear(self):
        for closed in (False, True):
            small, large = (
                steps(shell_parse._units.raw_function_definitions,
                      "f() { ; " * n + "} " * (n if closed else 0))
                for n in (100, 200)
            )
            self.assertTrue(small > 0 and large <= 2.2 * small, (small, large))

    def test_nested_bodies_are_blanked_once(self):
        small, large = (
            steps(masks._mask_function_definition_bodies, "f() { ; " * n + "} " * n)
            for n in (100, 200)
        )
        self.assertTrue(small > 0 and large <= 2.2 * small, (small, large))

    def test_unclosed_mask_scan_is_linear(self):
        small, large = (
            steps(masks._mask_function_definition_bodies, "f() { ; " * n)
            for n in (100, 200)
        )
        self.assertTrue(small > 0 and large <= 2.2 * small, (small, large))

    def test_unclosed_definition_scan_is_linear(self):
        small, large = (
            steps(state.collect_line_definitions, state.make_source_unit("f() { ; " * n, False),
                  state.initial_state(None), lambda *_: True)
            for n in (100, 200)
        )
        self.assertTrue(small > 0 and large <= 2.2 * small, (small, large))

    def test_mask_matches_original(self):
        self.assertEqual(fingerprint(masks._mask_function_definition_bodies),
                         "164c3ec587f2913de4752ca21a17f12ef9dc3b4e6592f78e020ac330fbcb1b4e")

    def test_definitions_match_original(self):
        self.assertEqual(fingerprint(lambda text: definitions(state.make_source_unit(text, False))),
                         "cb397cae5b8fe5a53c79db7dc2a121ae03be819e400fcbed88a690248dbe1fbc")


if __name__ == "__main__":
    unittest.main()
