"""Pass Swift source to the real hook as inert shell input."""

import pytest

from test_private_dirs import verdict, why, world  # noqa: F401
from test_python_division import bash


@pytest.mark.parametrize("member", [
    "processIdentifier", "systemUptime", "physicalMemory", "activeProcessorCount",
    "processorCount", "operatingSystemVersion", "operatingSystemVersionString",
    "isLowPowerModeEnabled", "thermalState",
])
def test_direct_process_metric(world, member):
    source = f"let value = ProcessInfo.processInfo.{member}"
    command = f"""python3 -c 'from pathlib import Path; Path("sample.swift").write_text("{source}")'"""
    proc = bash(world, command)
    assert verdict(proc) == "allow", why(proc)


@pytest.mark.parametrize("source", [
    "ProcessInfo",
    "let info = ProcessInfo.processInfo; print(info.processIdentifier)",
    "ProcessInfo.processInfo.environment",
    "ProcessInfo.processInfo.arguments",
    "ProcessInfo.processInfo.processName",
    "ProcessInfo.processInfo.hostName",
    "ProcessInfo.processInfo.processIdentifierExtra",
    "ProcessInfo\n.processInfo.processIdentifier",
    "ProcessInfo.processInfo.\nprocessIdentifier",
    "ProcessInfo/* gap */.processInfo.processIdentifier",
    "ProcessInfo.processInfo./* gap */processIdentifier",
    "ProcessInfo.processInfo.processIdentifier; ProcessInfo; ProcessInfo.processInfo.systemUptime",
])
def test_other_process_references_stay_denied(world, source):
    proc = bash(world, f"swift -e '{source}'")
    assert verdict(proc) == "deny"
    assert "environment read" in why(proc)
