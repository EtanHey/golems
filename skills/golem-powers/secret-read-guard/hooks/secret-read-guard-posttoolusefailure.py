#!/usr/bin/env python3
"""Distinct installer identity for Claude's warning-only failure event."""
import os
import sys

# Same preamble as the shared hook: a stdlib-named module planted next to this
# file must never be imported, even when it runs without `python3 -I`.
_HERE = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) != _HERE] + [_HERE]

import runpy

if __name__ == "__main__":
    hook = runpy.run_path(os.path.join(_HERE, "secret-read-guard-posttooluse.py"))
    sys.exit(hook["main"]("PostToolUseFailure"))
