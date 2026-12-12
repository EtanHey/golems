#!/usr/bin/env python3
"""Distinct installer identity for Claude's warning-only failure event."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().with_name("secret-read-guard-posttooluse.py")),
                   run_name="__main__")
