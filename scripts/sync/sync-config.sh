#!/usr/bin/env bash
# Sync repo MCP config from ~/.golems/config.yaml contextProfiles.
# Requires the golems Python runtime; install via golem-install --all.
set -euo pipefail

CONFIG_FILE="${GOLEMS_CONFIG:-$HOME/.golems/config.yaml}"
REPOS_BASE="${GOLEMS_REPOS_PATH:-$HOME/Gits}"
MODE="diff"
TARGET_REPO=""
VERBOSE=false

usage() {
  cat <<'USAGE'
Usage: scripts/sync/sync-config.sh [--diff|--enforce|--validate] [--repo NAME] [--config PATH] [--verbose]

Reads ~/.golems/config.yaml:
  - mcpServers: reusable server definitions
  - contextProfiles.<repo>.mcps.allow: per-repo allow-list

Modes:
  --diff      Print per-repo server additions/removals without writing (default)
  --enforce   Overwrite profiled repo .mcp.json files to match the allow-list
  --validate  Validate config structure and profile references
USAGE
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --diff) MODE="diff"; shift ;;
    --enforce) MODE="enforce"; shift ;;
    --validate) MODE="validate"; shift ;;
    --repo) TARGET_REPO="${2:-}"; shift 2 ;;
    --config) CONFIG_FILE="${2:-}"; shift 2 ;;
    --verbose) VERBOSE=true; shift ;;
    --help|-h) usage; exit 0 ;;
    *) echo "[sync-config] ERROR: unknown option: $1" >&2; usage; exit 2 ;;
  esac
done

YAML_PYTHON=python3
if [[ -x "$HOME/.golems/venv/bin/python3" ]]; then
  YAML_PYTHON="$HOME/.golems/venv/bin/python3"
fi
"$YAML_PYTHON" - "$CONFIG_FILE" "$REPOS_BASE" "$MODE" "$TARGET_REPO" "$VERBOSE" "$(dirname "$0")" <<'PY'
import copy
import json
import re
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote_plus

try:
    import yaml
except ModuleNotFoundError as exc:
    if exc.name == "yaml":
        print(
            "[sync-config] ERROR: missing Python dependency PyYAML. "
            "Run: bash skills/golem-powers/golem-install/scripts/install-python.sh",
            file=sys.stderr,
        )
        sys.exit(1)
    raise

config_file = Path(sys.argv[1]).expanduser()
repos_base_arg = Path(sys.argv[2]).expanduser()
mode = sys.argv[3]
target_repo = sys.argv[4] or None
verbose = sys.argv[5] == "true"

if not config_file.exists():
    print(f"[sync-config] ERROR: config not found: {config_file}", file=sys.stderr)
    sys.exit(1)

sys.path.insert(0, sys.argv[6])
from mcp_policy import apply_default_mcp_blocks

errors = []


def mapping(value, key, *, nullable=False):
    if value is None and nullable:
        return {}
    if not isinstance(value, dict):
        errors.append(f"{key} must be a mapping")
        return {}
    return value


# Check the original shapes before policy reads the maps and rewrites lists.
config = mapping(yaml.safe_load(config_file.read_text()), "config root")
profiles = mapping(config.get("contextProfiles", {}), "contextProfiles")
mcp_servers = mapping(config.get("mcpServers", {}), "mcpServers")
for name, server in mcp_servers.items():
    mapping(server, f"mcpServers.{name}")
mapping(config.get("mcpDefinitions"), "mcpDefinitions", nullable=True)
global_config = mapping(config.get("global"), "global", nullable=True)
mapping(global_config.get("mcps"), "global.mcps", nullable=True)
for name, profile in profiles.items():
    key = f"contextProfiles.{name}"
    profile = mapping(profile, key)
    mcps = mapping(profile.get("mcps"), f"{key}.mcps", nullable=True)
    for field in ("allow", "block"):
        value = mcps.get(field)
        if value is not None and not isinstance(value, list):
            errors.append(f"{key}.mcps.{field} must be a list")

if errors:
    for error in errors:
        print(f"[sync-config] ERROR: {error}", file=sys.stderr)
    sys.exit(1)

apply_default_mcp_blocks(config)
repos_base = Path(config.get("reposPath") or repos_base_arg).expanduser().resolve()

warnings = []
resolved_repo_paths = {}

if not profiles:
    errors.append("contextProfiles is missing or empty")
if not mcp_servers:
    errors.append("mcpServers is missing or empty")
if not repos_base.exists():
    errors.append(f"reposPath does not exist: {repos_base}")

if target_repo and target_repo not in profiles:
    valid_profiles = ", ".join(sorted(profiles)) or "-"
    print(
        f"[sync-config] ERROR: unknown profile(s): {target_repo}. "
        f"Valid profiles: {valid_profiles}",
        file=sys.stderr,
    )
    sys.exit(1)


def path_is_relative_to(path, base):
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


for profile_name, profile in profiles.items():
    if "/" in profile_name or "\\" in profile_name or ".." in profile_name:
        errors.append(f"profile '{profile_name}' must be a repo basename")
        continue
    repo_path = (repos_base / profile_name).resolve()
    if not path_is_relative_to(repo_path, repos_base):
        errors.append(f"profile '{profile_name}' escapes reposPath: {repo_path}")
    resolved_repo_paths.setdefault(repo_path, []).append(profile_name)
    mcps = profile.get("mcps") or {}
    allow = mcps.get("allow") or []
    block = mcps.get("block") or []
    overlap = sorted(set(allow) & set(block))
    if overlap:
        errors.append(f"profile '{profile_name}' has MCPs in both allow and block: {', '.join(overlap)}")
    for server_name in allow:
        if server_name not in mcp_servers:
            errors.append(f"profile '{profile_name}' allows undefined MCP server '{server_name}'")
    if not (profile.get("skills") or {}).get("allow"):
        warnings.append(f"profile '{profile_name}' has no skills.allow entries")

for repo_path, profile_names in resolved_repo_paths.items():
    if len(profile_names) > 1:
        errors.append(
            f"contextProfiles resolve to the same repo path {repo_path}: {', '.join(profile_names)}"
        )


# AIDEV-NOTE: MCP secrets travel in env, never args. Claude Code expands ${VAR}
# inside args, so a secret there lands in the MCP child's argv, readable by any
# local process through `ps`. Errors name the server and arg index only: the
# value (or a `--flag=value` arg) must never be echoed back.
# One predicate judges every secret NAME: a flag, a header, a NAME=value
# assignment, a URL query parameter. `key` counts only as the whole name or
# after `_` or `-` (api_key, X-Api-Key), so MONKEY, turkey, keychain and
# mon.key stay harmless; token/secret/password/passwd/apikey count as suffixes.
# A dot is not a boundary, so `api.key` is accepted too: a documented limit.
SECRET_NAME = re.compile(r"(token|secret|password|passwd|apikey|(^|[-_])key)$", re.IGNORECASE)
SECRET_ENV_REF = re.compile(r"\$\{[^}]*(token|secret|key|password)[^}]*\}", re.IGNORECASE)
SECRET_VALUE_PREFIXES = ("sbp_", "sk-", "ghp_", "github_pat_", "xox")
# an HTTP auth header or bearer credential (`-H "Authorization: Bearer ..."`)
AUTH_HEADER = re.compile(r"\bauthorization\s*:|\bbearer\s+\S", re.IGNORECASE)
# URL userinfo with a password (scheme, `://`, user, `:`, secret, at-sign, host)
URL_USERINFO = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^/\s@:]+:[^/\s@]+@")
HEADER_NAME = re.compile(r"^([A-Za-z0-9_.-]+)\s*:\s*\S")
ASSIGNMENT_NAME = re.compile(r"^([A-Za-z_][A-Za-z0-9_.]*)=")
# `sh -c "<script>"` and friends carry a whole command line in one arg; it is
# tokenized and checked like an args list, this many levels deep. Percent-
# decoding a query name also stops after this many rounds.
MAX_NESTING = 3


def is_secret_name(name):
    return bool(name) and bool(SECRET_NAME.search(name))


def is_secret_flag(arg):
    if not arg.startswith("-"):
        return False
    return is_secret_name(arg.lstrip("-").split("=", 1)[0])


def without_fragment(value):
    """value up to its first `#`: a URL fragment is never sent as a query."""
    return value.split("#", 1)[0]


def query_param_names(value):
    """Decoded names of the parameters in value's URL query, if it has one."""
    value = without_fragment(value)
    if "?" not in value:
        return
    query = value.split("?", 1)[1]
    for part in re.split(r"[&;]", query):
        if "=" not in part:
            continue
        name = part.split("=", 1)[0]
        # A server's URL parser decodes `api%5Fkey` to `api_key`; decode until
        # stable so a double-encoded name cannot slip through either.
        for _ in range(MAX_NESTING):
            decoded = unquote_plus(name)
            if decoded == name:
                break
            name = decoded
        yield name


def is_secret_value(value):
    if "op://" in value or SECRET_ENV_REF.search(value):
        return True
    if AUTH_HEADER.search(value) or URL_USERINFO.search(value):
        return True
    for pattern in (HEADER_NAME, ASSIGNMENT_NAME):
        match = pattern.match(value)
        if match and is_secret_name(match.group(1)):
            return True
    if any(is_secret_name(name) for name in query_param_names(value)):
        return True
    return value.startswith(SECRET_VALUE_PREFIXES)


def split_command_line(value):
    try:
        return shlex.split(value)
    except ValueError:
        return value.split()


def secret_arg_indexes(args, depth=0):
    flagged = []
    skip_next = False
    for index, arg in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if not isinstance(arg, str):
            continue
        if is_secret_flag(arg):
            flagged.append(index)
            # `--flag value`: the value is covered by flagging its flag.
            skip_next = "=" not in arg
            continue
        candidates = [arg]
        # `--url=<url>`: judge the value after the first `=`, but only an `=`
        # before any fragment, or `#x=1?api_key=` would pose as a query.
        head = without_fragment(arg)
        if "=" in head:
            candidates.append(head.split("=", 1)[1])
        if any(is_secret_value(candidate) for candidate in candidates):
            flagged.append(index)
            continue
        if depth < MAX_NESTING and any(ch.isspace() for ch in arg):
            if secret_arg_indexes(split_command_line(arg), depth + 1):
                flagged.append(index)
    return flagged


for server_name, server in mcp_servers.items():
    args = server.get("args")
    if not isinstance(args, list):
        continue
    for index in secret_arg_indexes(args):
        errors.append(
            f"mcpServers.{server_name}.args[{index}] is secret-bearing; argv is visible to every "
            f"local process via `ps`. Move the secret into mcpServers.{server_name}.env "
            f"(the server reads it from its environment)"
        )

if mode == "validate":
    for warning in warnings:
        print(f"[sync-config] WARNING: {warning}", file=sys.stderr)
    if errors:
        for error in errors:
            print(f"[sync-config] ERROR: {error}", file=sys.stderr)
        sys.exit(1)
    print(f"[sync-config] Config valid: {len(profiles)} profiles, {len(mcp_servers)} MCP servers, repos={repos_base}")
    sys.exit(0)

if errors:
    for error in errors:
        print(f"[sync-config] ERROR: {error}", file=sys.stderr)
    sys.exit(1)


def generated_mcp(profile_name, profile):
    allow = (profile.get("mcps") or {}).get("allow") or []
    servers = {name: copy.deepcopy(mcp_servers[name]) for name in allow}
    return {
        "_note": f"Generated by scripts/sync/sync-config.sh from ~/.golems/config.yaml (profile: {profile_name})",
        "_generated": True,
        "mcpServers": servers,
    }


class InvalidMcpJsonError(Exception):
    pass


def invalid_json_backup_path(path):
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate = path.with_name(f"{path.name}.invalid.{timestamp}")
    counter = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.name}.invalid.{timestamp}.{counter}")
        counter += 1
    return candidate


def server_keys(path):
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise InvalidMcpJsonError(f"{path} is invalid JSON: {exc}") from exc
    return set((data.get("mcpServers") or {}).keys())


changed = []
unchanged = []
missing_repos = []

for profile_name, profile in profiles.items():
    if target_repo and profile_name != target_repo:
        continue

    # Symlink policy: resolve before containment; symlink escapes are rejected.
    repo_path = (repos_base / profile_name).resolve()
    if not path_is_relative_to(repo_path, repos_base):
        print(f"[sync-config] ERROR: profile '{profile_name}' escapes reposPath", file=sys.stderr)
        sys.exit(1)
    if not repo_path.exists():
        missing_repos.append(profile_name)
        if verbose:
            print(f"[sync-config] SKIP missing repo: {repo_path}", file=sys.stderr)
        continue

    mcp_path = repo_path / ".mcp.json"
    if mcp_path.is_symlink():
        print(
            f"[sync-config] ERROR: refusing to follow symlinked target for profile '{profile_name}': {mcp_path}",
            file=sys.stderr,
        )
        sys.exit(1)
    desired = generated_mcp(profile_name, profile)
    desired_text = json.dumps(desired, indent=2) + "\n"
    current_text = mcp_path.read_text() if mcp_path.exists() else ""

    if current_text == desired_text:
        unchanged.append(str(mcp_path))
        continue

    invalid_json_backup = None
    try:
        current_servers = server_keys(mcp_path)
    except InvalidMcpJsonError as exc:
        if mode != "enforce":
            print(f"[sync-config] ERROR: {exc}", file=sys.stderr)
            sys.exit(1)
        invalid_json_backup = invalid_json_backup_path(mcp_path)
        print(
            f"[sync-config] WARNING: {exc}; backing up to {invalid_json_backup} before regeneration",
            file=sys.stderr,
        )
        current_servers = set()
    desired_servers = set(desired["mcpServers"].keys())
    added = sorted(desired_servers - current_servers)
    removed = sorted(current_servers - desired_servers)
    same_keys = not added and not removed and mcp_path.exists()

    if mode == "diff":
        print(f"{mcp_path}")
        print(f"  + {', '.join(added) if added else '-'}")
        print(f"  - {', '.join(removed) if removed else '-'}")
        if same_keys:
            print("  ~ server definitions changed")
        changed.append(str(mcp_path))
    elif mode == "enforce":
        if invalid_json_backup:
            mcp_path.replace(invalid_json_backup)
        mcp_path.write_text(desired_text)
        print(f"[sync-config] WROTE {mcp_path}")
        changed.append(str(mcp_path))
    else:
        print(f"[sync-config] ERROR: unsupported mode: {mode}", file=sys.stderr)
        sys.exit(2)

if target_repo and not changed and not unchanged and missing_repos:
    print(f"[sync-config] ERROR: target repo/profile not found or missing: {target_repo}", file=sys.stderr)
    sys.exit(1)

print(f"[sync-config] Summary: {len(changed)} changed, {len(unchanged)} unchanged, {len(missing_repos)} missing repos")
if missing_repos and verbose:
    print(f"[sync-config] Missing repos: {', '.join(missing_repos)}")
PY
