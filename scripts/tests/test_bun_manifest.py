"""Keep every Bun target and its install policy when regrouping suites."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "scripts/ci/bun-suites.json"


def targets(commands):
    result = {}
    for command in commands:
        flags = command[:command.index("test") + 1]
        assert flags in (["bun", "test"], ["bun", "--no-install", "test"])
        paths = command[len(flags):]
        assert paths
        for path in paths:
            assert path.startswith("./") and (ROOT / path).exists(), path
            assert path not in result, path
            result[path] = flags
    return result


def test_bun_manifest_coverage():
    inventory = json.loads((ROOT / "scripts/tests/fixtures/ci-split/command-inventory.json").read_text())
    expected = targets(cmd.split() for cmd in inventory["rows"]["script-tests/bun"])
    expected["./scripts/tests/install-hooks-policy.test.mjs"] = ["bun", "test"]
    manifest = json.loads(MANIFEST.read_text())
    assert manifest["ownHome"] is True
    assert targets(unit["command"] for unit in manifest["units"]) == expected
