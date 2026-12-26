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
            target = ROOT / path
            assert path.startswith("./") and target.exists(), path
            files = sorted(target.rglob("*.test.*")) if target.is_dir() else [target]
            assert files, path
            for file in files:
                assert file.is_file() and file not in result, file
                result[file] = flags
    return result


def test_bun_manifest_coverage():
    inventory = json.loads((ROOT / "scripts/tests/fixtures/ci-split/command-inventory.json").read_text())
    expected = targets(cmd.split() for cmd in inventory["rows"]["script-tests/bun"][1:])
    manifest = json.loads(MANIFEST.read_text())
    assert manifest["ownHome"] is True
    assert targets(unit["command"] for unit in manifest["units"]) == expected


def test_bun_deadline_isolation():
    units = {unit["name"]: unit for unit in json.loads(MANIFEST.read_text())["units"]}
    for name in ("install-hooks-policy", "ratchet-pre-push", "ratchet-post-merge"):
        assert "quiet" not in units[name] and "alone" not in units[name]
    for name in ("install-hooks-timeout", "repogolem-secrets", "hooks-fail-open", "python-and-scan"):
        assert units[name]["quiet"]
