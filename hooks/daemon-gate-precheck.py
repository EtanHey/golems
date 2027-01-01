#!/usr/bin/env python3
"""Block PR merges for VoiceLayer daemon changes without runtime proof."""

from __future__ import annotations

import os
import sys

# AIDEV-NOTE: no hook dir is ever FIRST on sys.path, even when this file runs
# without the launcher: the stdlib must win over anything planted beside it.
_HOOK_DIR = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) != _HOOK_DIR] + [_HOOK_DIR]

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path


DAEMON_PREFIXES = ("flow-bar/", "launchd/")
DAEMON_EXACT = {
    "src/whisper-server.ts",
    "src/mcp-daemon.ts",
    "src/mcp-framing.ts",
    "src/mcp-handler.ts",
    "src/mcp-socket-owner.ts",
    "src/mcp-tools.ts",
    "src/daemon.ts",
    "src/daemon-health.ts",
    "src/log-rotation.ts",
    "src/paths.ts",
    "src/process-lock.ts",
    "src/resolve-binary.ts",
    "src/socket-client.ts",
    "src/socket-handlers.ts",
    "src/socket-protocol.ts",
    "src/cli/voicelayer.sh",
}


def allow() -> None:
    json.dump({}, sys.stdout)
    sys.exit(0)


def block(reason: str) -> None:
    json.dump({"decision": "block", "reason": reason}, sys.stdout)
    sys.exit(2)


def run(cmd: list[str], cwd: Path, timeout: int | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd), text=True, capture_output=True, check=False, timeout=timeout)


def repo_root(start: Path) -> Path | None:
    result = run(["git", "rev-parse", "--show-toplevel"], start)
    if result.returncode != 0:
        return None
    return Path(result.stdout.strip())


def is_voicelayer_repo(root: Path) -> bool:
    """Scope the gate to the VoiceLayer repo ONLY.

    The DAEMON_PREFIXES (esp. ``launchd/``) and several src/ names are generic
    dir/file names that also occur in other repos (e.g. mcplayer ships
    ``launchd/com.mcplayer.bus.plist``). Without this check the VoiceLayer F5
    dictation gate false-fires on ANY repo's merge. Match via the git
    remote so VoiceLayer worktrees (voicelayer-*) still gate correctly.
    """
    result = run(["git", "remote", "get-url", "origin"], root)
    if result.returncode == 0 and "voicelayer" in result.stdout.strip().lower():
        return True
    # Fallback for a remote-less checkout: match the repo dir name.
    return root.name.lower().startswith("voicelayer")


def merge_commands(command: str, start: Path):
    """Yield the working directory, repository and selector for each merge."""
    if "gh" not in command or "merge" not in command:
        return
    separators = ";&|()\n"
    lexer = shlex.shlex(command, posix=True, punctuation_chars=separators)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        return

    words = []
    for token in [*tokens, ";"]:
        if not token or token.strip(separators):
            words.append(token)
            continue
        args, words = words, []
        if len(args) == 2 and args[0] == "cd" and token.strip() == "&&":
            directory = start / os.path.expanduser(args[1])
            if directory.is_dir():
                start = directory
            continue

        if not args or (args[0] in ("echo", "printf", "rg", "grep") and "--admin" not in args):
            continue

        target = os.environ.get("GH_REPO") or None  # gh reads it too
        for i, word in enumerate(args):
            if word.startswith("GH_REPO="):
                target = word.split("=", 1)[1]
            elif Path(word).name == "gh":
                yield from merge_target(args[i + 1 :], start, target)


def merge_target(args: list[str], start: Path, target: str | None):
    positional = []
    options = iter(args)
    for option in options:
        if option in ("--help", "-h", "--disable-auto"):
            return
        if option in ("--repo", "-R"):
            target = next(options, None)
        elif option.startswith("--repo="):
            target = option.split("=", 1)[1]
        elif option.startswith("-R"):
            target = option[2:].removeprefix("=")
        elif option in (
            "--match-head-commit", "--author-email", "-A", "--body", "-b",
            "--body-file", "-F", "--subject", "-t",
        ):
            next(options, None)
        elif option == "--":
            positional.extend(options)
        elif option != "}" and not option.startswith("-"):
            positional.append(option)
    if positional[:2] == ["pr", "merge"]:
        yield start, target, positional[2] if len(positional) > 2 else None


def daemon_path(path: str) -> bool:
    if path.startswith("flow-bar/Tests/"):
        return False
    if any(path.startswith(prefix) for prefix in DAEMON_PREFIXES):
        return True
    if path in DAEMON_EXACT:
        return True
    name = Path(path).name
    if path.startswith("src/") and name.startswith("mcp-server") and name.endswith(".ts"):
        return True
    if path.startswith("src/") and name.startswith("socket-") and name.endswith(".ts"):
        return True
    return False


def current_head_sha(root: Path) -> str | None:
    result = run(["git", "rev-parse", "HEAD"], root)
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def current_branch_changed_files(root: Path) -> list[str]:
    base_ref = os.environ.get("VOICELAYER_DAEMON_GATE_BASE_REF")
    candidates = [base_ref] if base_ref else ["origin/main", "main", "HEAD~1"]
    for candidate in candidates:
        if not candidate:
            continue
        merge_base = run(["git", "merge-base", "HEAD", candidate], root)
        if merge_base.returncode == 0 and merge_base.stdout.strip():
            diff = run(["git", "diff", "--name-only", f"{merge_base.stdout.strip()}...HEAD"], root)
            if diff.returncode == 0:
                return [line for line in diff.stdout.splitlines() if line]
        diff = run(["git", "diff", "--name-only", f"{candidate}...HEAD"], root)
        if diff.returncode == 0:
            return [line for line in diff.stdout.splitlines() if line]
    return []


def pr_changed_files(root: Path, selector: str, target: str | None = None) -> tuple[list[str], str | None]:
    repo_args = ["--repo", target] if target else []
    try:
        diff = run(["gh", "pr", "diff", selector, "--name-only", *repo_args], root, timeout=10)
        view = run(["gh", "pr", "view", selector, "--json", "headRefOid", "--jq", ".headRefOid", *repo_args], root, timeout=10)
    except OSError:
        block("Cannot run gh to check the VoiceLayer PR. Verify the target before merging.")
    except subprocess.TimeoutExpired:
        block("GitHub did not answer within 10 seconds, so the VoiceLayer PR is not checked. Retry the merge.")
    if diff.returncode != 0 or view.returncode != 0 or not view.stdout.strip():
        if target:
            block(f"Cannot verify the diff and head of {target} PR {selector}. Retry before merging.")
        return current_branch_changed_files(root), current_head_sha(root)
    return [line for line in diff.stdout.splitlines() if line], view.stdout.strip()


def has_runtime_artifact(root: Path, sha: str) -> bool:
    if not sha:
        return False
    try:
        result = run(["git", "worktree", "list", "--porcelain", "-z"], root)
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return False
    if result.returncode != 0:
        return False
    marker = f"Verified-Runtime: {sha}"
    for field in result.stdout.split("\0"):
        if not field.startswith("worktree "):
            continue
        verified = Path(field.removeprefix("worktree ")) / ".verified"
        try:
            for candidate in verified.glob("verified-runtime-*.txt"):
                try:
                    if marker in candidate.read_text():
                        return True
                except (OSError, UnicodeError):
                    continue
        except OSError:
            continue
    return False


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        allow()

    if payload.get("tool_name") != "Bash":
        allow()

    command = payload.get("tool_input", {}).get("command", "")
    start = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    for cwd, target, selector in merge_commands(command, start):
        check_merge(cwd, target, selector)
    allow()


def check_merge(start: Path, target_repo: str | None, selector: str | None) -> None:
    root = repo_root(start)
    if target_repo:
        if target_repo.rsplit("/", 1)[-1].lower() != "voicelayer":
            return
        if not selector:
            block(f"Specify the PR to verify for {target_repo} before merging.")
    elif root is None or not is_voicelayer_repo(root):
        return

    if selector:
        files, sha = pr_changed_files(root or start, selector, target_repo)
    else:
        files, sha = current_branch_changed_files(root), current_head_sha(root)

    daemon_files = [path for path in files if daemon_path(path)]
    if not daemon_files:
        return

    if root and sha and has_runtime_artifact(root, sha):
        return

    daemon_list = "\n".join(f"  - {path}" for path in daemon_files[:20])
    expected = f"Verified-Runtime: {sha}" if sha else "Verified-Runtime: <head-sha>"
    block(
        "BLOCKED: NON-NEGOTIABLE DAEMON VERIFICATION GATE violated.\n\n"
        "You attempted `gh pr merge` for a branch/PR that touches VoiceLayer "
        "daemon/socket/MCP files without a matching runtime verification artifact.\n\n"
        f"Changed daemon files:\n{daemon_list}\n\n"
        "Required remediation:\n"
        "1. Run `./scripts/voicelayer-verify.sh --corpus` in the PR's own checkout. "
        "It runs unattended in 2 to 3 minutes.\n"
        f"2. Check that the proof in `.verified/` contains `{expected}`.\n"
        f"3. Add `{expected}` to the PR body before merging.\n\n"
        "If you merged without the verify artifact, brain_store the violation immediately as an orc-correction."
    )


if __name__ == "__main__":
    main()
