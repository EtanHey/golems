"""A secret is never written inside a repo folder (owner ruling, 23 Dec 2026).

Every case goes as JSON through the real hook entry points: the Claude
launcher with the PreToolUse hook, and the Codex adapter (Bash through the
secret-read-guard gate, native apply_patch through the tmp-block gate, which
is already registered on apply_patch). Shell text never runs.

Credentials are invented and assembled at run time from a seeded generator,
so this file holds no credential literal. Failure output names cases only.
"""
import json
import os
from pathlib import Path
import random
import shutil
import string
import subprocess
import sys
import tempfile

import pytest

ROOT = Path(__file__).resolve().parents[4]
HOOK = ROOT / "skills/golem-powers/secret-read-guard/hooks/secret-read-guard-pretooluse.py"
LAUNCHER = ROOT / "scripts/hooks/fail-open.py"
ADAPTER = ROOT / "scripts/hooks/codex-policy-hook.py"

_RNG = random.Random(20261223)


def invented(length=32):
    """A random-looking key body: mixed case and digits, no runs or repeats."""
    while True:
        value = "".join(_RNG.choice(string.ascii_letters + string.digits) for _ in range(length))
        if any(c.isdigit() for c in value) and len(set(value)) > length // 2:
            return value


KEY = invented()
HEX40 = "".join(_RNG.choice("0123456789abcdef") for _ in range(40))
HEX64 = "".join(_RNG.choice("0123456789abcdef") for _ in range(64))


@pytest.fixture
def world(monkeypatch):
    scratch = ROOT / "docs.local/secret-read-guard-tests"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as base:
        base = Path(base)
        home = base / "home"
        repo = home / "repo"
        for folder in (home / ".config/tool", repo / "src", repo / "config", repo / "ignored",
                       home / "linked-wt/src", home / "notes"):
            folder.mkdir(parents=True, exist_ok=True)
        git = shutil.which("git")
        subprocess.run([git, "init", "-q", str(repo)], check=True, capture_output=True,
                       env={"PATH": os.environ.get("PATH", ""), "HOME": str(home)})
        (repo / ".gitignore").write_text("ignored/\n")
        # A linked worktree marks itself with a .git FILE, not a folder; this
        # one sits outside the main checkout, so only that file makes it a repo.
        (home / "linked-wt/.git").write_text(f"gitdir: {repo}/.git/worktrees/linked-wt\n")
        (repo / "README.md").write_text("demo\n")
        (repo / "src/app.ts").write_text("export const x = 1;\n")
        (repo / "notes.txt").write_text("notes\n")
        (repo / "existing.env").write_text("DEMO_FLAG=1\n")
        (home / ".config/tool/prod.env").write_text("DEMO_FLAG=1\n")
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("SECRET_READ_GUARD_LEDGER", str(base / "ledger.jsonl"))
        yield {"base": base, "home": home, "repo": repo}


def run(payload, host="claude"):
    if host == "claude":
        argv = [sys.executable, "-I", "-B", str(LAUNCHER), "--fail-closed", str(HOOK)]
    else:
        gate = "tmp-block" if payload["tool_name"] == "apply_patch" else "secret-read-guard"
        argv = [sys.executable, str(ADAPTER), gate]
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ["HOME"],
           "SECRET_READ_GUARD_LEDGER": os.environ["SECRET_READ_GUARD_LEDGER"]}
    return subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True,
                          timeout=30, env=env)


def decide(world, tool, tool_input, host="claude", cwd=None):
    payload = {"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or world["repo"])}
    if host == "codex":
        payload["tool_input"] = {**tool_input, "cwd": payload["cwd"]}
    proc = run(payload, host)
    assert proc.returncode in (0, 2)
    value = json.loads(proc.stdout)
    # The adapter reports both decisions at exit zero.
    assert (proc.returncode == 2) == (host == "claude" and value != {})
    if value == {}:
        return "allow", ""
    specific = value.get("hookSpecificOutput", {})
    assert specific.get("permissionDecision") == "deny"
    return "deny", specific["permissionDecisionReason"]


def patch(*sections):
    return "\n".join(["*** Begin Patch", *sections, "*** End Patch"])


def add_file(path, text):
    return "\n".join([f"*** Add File: {path}", *("+" + line for line in text.split("\n"))])


def b64(length):
    """A base64-looking body (letters, digits, + and /)."""
    return "".join(_RNG.choice(string.ascii_letters + string.digits + "+/") for _ in range(length))


_PEM_LINES = [b64(64) for _ in range(4)]
KEY_JSON = ('{"type": "service_account", "private_key": "-----BEGIN ' + 'PRIVATE KEY-----\\n'
            + "\\n".join(_PEM_LINES) + '\\n-----END ' + 'PRIVATE KEY-----\\n"}\n')
KEY_WITH_HEADERS = ("-----BEGIN RSA " + "PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,"
                    + HEX40[:32].upper() + "\n\n" + "\n".join(_PEM_LINES) + "\n")
KEY_BLOCK = ("-----BEGIN PGP " + "PRIVATE KEY BLOCK-----\nVersion: demo 1\n\n" + "\n".join(_PEM_LINES) + "\n")
JWT_HEAD = "eyJ" + invented(30) + ".eyJ" + invented(40)
SIGNED_JWT = JWT_HEAD + "." + invented(43)


# --- Refused: every covered write form ---------------------------------------

REFUSED = {
    # Rule 1: a secret file by name, wherever in the working tree.
    "write-env": ("claude", "Write", lambda w: {"file_path": str(w["repo"] / ".env"), "content": "DEMO=1\n"}),
    "write-env-local": ("claude", "Write", lambda w: {"file_path": str(w["repo"] / "config/.env.local"),
                                                      "content": "DEMO=1\n"}),
    "write-ignored-folder": ("claude", "Write", lambda w: {"file_path": str(w["repo"] / "ignored/auth.json"),
                                                           "content": "{}\n"}),
    "write-linked-worktree": ("claude", "Write", lambda w: {"file_path": str(w["home"] / "linked-wt/src/.env"),
                                                            "content": "DEMO=1\n"}),
    # Rule 2: a real-looking credential in any file.
    "write-credential": ("claude", "Write", lambda w: {"file_path": str(w["repo"] / "src/config.py"),
                                                       "content": f'API_KEY = "{KEY}"\n'}),
    "edit-credential": ("claude", "Edit", lambda w: {"file_path": str(w["repo"] / "src/app.ts"),
                                                     "old_string": "export const x = 1;",
                                                     "new_string": f'const authToken = "{KEY}";'}),
    "multiedit-credential": ("claude", "MultiEdit", lambda w: {
        "file_path": str(w["repo"] / "src/app.ts"),
        "edits": [{"old_string": "export", "new_string": "export"},
                  {"old_string": "x = 1", "new_string": f"x = {{password: '{KEY}'}}"}]}),
    "notebook-credential": ("claude", "NotebookEdit", lambda w: {
        "notebook_path": str(w["repo"] / "nb.ipynb"), "new_source": f"client_secret = '{KEY}'"}),
    "url-password": ("claude", "Write", lambda w: {"file_path": str(w["repo"] / "config/db.yaml"),
                                                   "content": f"url: postgres://app:{KEY}@db.internal/app\n"}),
    "private-key": ("claude", "Write", lambda w: {
        "file_path": str(w["repo"] / "config/deploy.pem"),
        "content": "-----BEGIN RSA " + "PRIVATE KEY-----\n" + "\n".join(invented(64) for _ in range(4)) + "\n"}),
    # Shell, plain forms (Claude Bash and Codex Bash share the reader).
    "bash-echo-env": ("claude", "Bash", lambda w: {"command": "echo DEMO=1 > .env"}),
    "bash-echo-credential": ("claude", "Bash", lambda w: {"command": f"echo 'SERVICE_TOKEN={KEY}' >> notes.txt"}),
    "bash-heredoc-env": ("claude", "Bash", lambda w: {"command": "cat > .env <<'EOF'\nDEMO=1\nEOF"}),
    "bash-heredoc-credential": ("claude", "Bash", lambda w: {
        "command": f"cat > src/settings.py <<'EOF'\nSECRET_KEY = '{KEY}'\nEOF"}),
    "bash-tee": ("claude", "Bash", lambda w: {"command": "printf 'DEMO=1\\n' | tee -a config/.env.local"}),
    "bash-cp-into-repo": ("claude", "Bash", lambda w: {"command": "cp ~/.config/tool/prod.env config/"}),
    "bash-cp-target-dir": ("claude", "Bash", lambda w: {"command": "cp -t config ~/.config/tool/prod.env"}),
    "bash-cp-onto-name": ("claude", "Bash", lambda w: {"command": "cp ~/.config/tool/prod.env ./.env"}),
    "bash-cp-backup-in-repo": ("claude", "Bash", lambda w: {"command": "cp existing.env existing.env.bak-2026-12-23"}),
    "bash-cd-then-write": ("claude", "Bash", lambda w: {"command": "cd config && echo DEMO=1 > .env.production"}),
    # `sed` on a secret NAME is refused by the read rule first (unchanged).
    "bash-sed-in-place": ("claude", "Bash", lambda w: {"command": f"sed -i '' 's/x = 1/token = \"{KEY}\"/' src/app.ts"}),
    "subscript-assignment": ("claude", "Write", lambda w: {"file_path": str(w["repo"] / "src/cfg.py"),
                                                           "content": f"cfg['api_key'] = '{KEY}'\n"}),
    "bash-var-set-in-command": ("claude", "Bash", lambda w: {
        "command": f'K={KEY}; echo "SERVICE_TOKEN=$K" > src/a.sh'}),
    "bash-printf-argument": ("claude", "Bash", lambda w: {
        "command": f"printf 'SERVICE_TOKEN=%s\\n' {KEY} > src/b.sh"}),
    "codex-bash-env": ("codex", "Bash", lambda w: {"command": "echo DEMO=1 > .env"}),
    "codex-bash-credential": ("codex", "Bash", lambda w: {
        "command": f"cat > src/settings.py <<'EOF'\napi_key: {KEY}\nEOF"}),
    "codex-patch-add-env": ("codex", "apply_patch", lambda w: {"command": patch(add_file(".env", "DEMO=1"))}),
    "codex-patch-credential": ("codex", "apply_patch", lambda w: {"command": patch(
        "*** Update File: src/app.ts", "@@", "-export const x = 1;", f'+const apiKey = "{KEY}";')}),
    "codex-patch-move-onto-name": ("codex", "apply_patch", lambda w: {"command": patch(
        "*** Update File: notes.txt", "*** Move to: config/.env", "@@", "-notes", "+DEMO=1")}),
    "codex-shell-patch": ("codex", "Bash", lambda w: {
        "command": "apply_patch <<'EOF'\n" + patch(add_file("auth.json", "{}")) + "\nEOF"}),
    # More private-key and token layouts, under any key name.
    "private-key-json": ("claude", "Write", lambda w: {"file_path": str(w["repo"] / "config/service.json"),
                                                       "content": KEY_JSON}),
    "codex-private-key-json": ("codex", "apply_patch", lambda w: {"command": patch(
        add_file("config/service.json", KEY_JSON))}),
    "private-key-headers": ("claude", "Write", lambda w: {"file_path": str(w["repo"] / "config/legacy.pem"),
                                                          "content": KEY_WITH_HEADERS}),
    "codex-private-key-headers": ("codex", "apply_patch", lambda w: {"command": patch(
        add_file("config/legacy.pem", KEY_WITH_HEADERS.rstrip("\n")))}),
    "private-key-block": ("claude", "Write", lambda w: {"file_path": str(w["repo"] / "config/signing.asc"),
                                                        "content": KEY_BLOCK}),
    "codex-private-key-block": ("codex", "apply_patch", lambda w: {"command": patch(
        add_file("config/signing.asc", KEY_BLOCK.rstrip("\n")))}),
    "jwt-after-equals": ("claude", "Write", lambda w: {"file_path": str(w["repo"] / "src/env.sh"),
                                                       "content": f"export SERVICE_ROLE={SIGNED_JWT}\n"}),
    "codex-jwt-after-equals": ("codex", "apply_patch", lambda w: {"command": patch(
        add_file("src/env.sh", f"export SERVICE_ROLE={SIGNED_JWT}"))}),
}


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_patch_example_is_only_printed(world, host):
    body = patch(add_file("auth.json", "{}"))
    example = f"echo 'apply_patch\n{body}'"
    for command in (f"apply_patch '{body}'", example + " | apply_patch", example + " > auth.json",
                    f"""echo "$(apply_patch '{body}')" """):
        decision, reason = decide(world, "Bash", {"command": command}, host)
        assert decision == "deny" and "inside a Git working tree" in reason
    cwd = str(world["repo"])
    proc = run({"tool_name": "Bash", "tool_input": {"command": example, "cwd": cwd}, "cwd": cwd}, host)
    assert proc.returncode == 0 and json.loads(proc.stdout) == {}, proc.stdout + proc.stderr


@pytest.mark.parametrize("case", sorted(REFUSED))
def test_refused(world, case):
    host, tool, build = REFUSED[case]
    decision, reason = decide(world, tool, build(world), host)
    assert decision == "deny", case
    assert "inside a Git working tree" in reason, case
    assert "~/.config/<tool>/<name>.env" in reason, case
    assert KEY not in reason and KEY[:12] not in reason, case


def test_refusal_names_the_invented_form_and_logs_the_rule(world):
    _, reason = decide(world, "Write", {"file_path": str(world["repo"] / "src/k.py"), "content": f"token={KEY}"})
    assert "EXAMPLE, FAKE, DUMMY, PLACEHOLDER or REDACTED" in reason
    rows = [json.loads(line) for line in (world["base"] / "ledger.jsonl").read_text().splitlines()]
    assert rows[-1]["rule"] == "secret-in-repo" and KEY not in json.dumps(rows)


# --- Allowed: not credentials ---------------------------------------------------

NOT_CREDENTIALS = {
    "guard-placeholder": "API_KEY=sk-ant-EXAMPLE-" + "A" * 40,
    "your-key-words": 'API_KEY="your-api-key-goes-here-0001"',
    # Without their marker these two would be refused (same KEY as the refused cases).
    "marker-word-in-body": f'API_KEY="example{KEY}"\nTOKEN=FAKE{KEY}',
    "docs-ellipsis": f'const apiKey = "{KEY}...";',
    "ascending-run": "STRIPE_KEY=sk_live_ABCDEFGHIJKLMNOP123456\ntoken: Zq9" + "abcdefgh" + "Lm2Xw7Rt",
    "repeated-unit": "token = '" + "aB3" * 10 + "'\naccess_token: ya29." + "A" * 30,
    "angle-placeholder": "API_KEY=<your-key>",
    "var-reference": "API_KEY=$OPENAI_API_KEY_V2\nTOKEN=${GITHUB_TOKEN_2026}",
    "process-env": "const apiKey = process.env.OPENAI_API_KEY_V2;",
    "name-without-value": "OPENAI_API_KEY=\napiKey: string;\npassword: z.string().min(12),",
    "hash": f'token_sha256 = "{HEX64}"\npassword_hash: sha256:{HEX64}',
    "commit-id": f"auth_commit = {HEX40}\ntoken_rev: {HEX40[:12]}",
    "runtime-assembled": "TOKEN = 'ghp_' + 'z' * 36\nSECRET = 'sk-ant-api03-' + 'Q' * 40",
    "author-line": "Author: claudeOpusWorker-T3C0-r2",
}


@pytest.mark.parametrize("surface", ["claude-write", "claude-bash", "codex-bash", "codex-patch"])
@pytest.mark.parametrize("case", sorted(NOT_CREDENTIALS))
def test_not_credentials_allow(world, case, surface):
    text = NOT_CREDENTIALS[case]
    target = "src/fixture_values.txt"
    if surface == "claude-write":
        result = decide(world, "Write", {"file_path": str(world["repo"] / target), "content": text})
    elif surface in ("claude-bash", "codex-bash"):
        result = decide(world, "Bash", {"command": f"cat > {target} <<'EOF'\n{text}\nEOF"},
                        "claude" if surface == "claude-bash" else "codex")
    else:
        result = decide(world, "apply_patch", {"command": patch(add_file(target, text))}, "codex")
    assert result[0] == "allow", (case, surface)


# --- Allowed: unchanged behaviour ----------------------------------------------

UNCHANGED = {
    "read-file": ("claude", "Bash", lambda w: {"command": "cat README.md"}),
    "codex-read-file": ("codex", "Bash", lambda w: {"command": "head -n 3 README.md"}),
    "write-outside-repo": ("claude", "Write", lambda w: {"file_path": str(w["home"] / ".config/tool/new.env"),
                                                         "content": f"SERVICE_TOKEN={KEY}\n"}),
    "bash-outside-repo": ("claude", "Bash", lambda w: {"command": f"echo 'SERVICE_TOKEN={KEY}' > ~/notes/x.env"}),
    "codex-outside-repo": ("codex", "apply_patch", lambda w: {"command": patch(
        add_file(str(w["home"] / "notes/y.env"), f"SERVICE_TOKEN={KEY}"))}),
    "empty-existing-write": ("claude", "Write", lambda w: {"file_path": str(w["repo"] / "existing.env"),
                                                           "content": ""}),
    "empty-existing-bash": ("claude", "Bash", lambda w: {"command": ": > existing.env"}),
    "empty-existing-codex": ("codex", "Bash", lambda w: {"command": "> existing.env"}),
    "remove-text-edit": ("claude", "Edit", lambda w: {"file_path": str(w["repo"] / "existing.env"),
                                                      "old_string": "DEMO_FLAG=1\n", "new_string": ""}),
    "delete-file-patch": ("codex", "apply_patch", lambda w: {"command": patch("*** Delete File: existing.env")}),
    "remove-lines-patch": ("codex", "apply_patch", lambda w: {"command": patch(
        "*** Update File: existing.env", "@@", "-DEMO_FLAG=1")}),
    "rm-secret-file": ("claude", "Bash", lambda w: {"command": "rm existing.env"}),
    "example-file": ("claude", "Write", lambda w: {"file_path": str(w["repo"] / ".env.example"),
                                                   "content": "OPENAI_API_KEY=<your-key>\n"}),
    "codex-example-file": ("codex", "apply_patch", lambda w: {"command": patch(
        add_file(".env.example", "OPENAI_API_KEY=<your-key>"))}),
    "fixture-invented-key": ("claude", "Write", lambda w: {
        "file_path": str(w["repo"] / "src/test_keys.py"),
        "content": "KEY = 'sk-ant-api03-' + 'Q' * 40\nLITERAL = 'sk-ant-EXAMPLE-" + "A" * 40 + "'\n"}),
    "codex-fixture-invented-key": ("codex", "apply_patch", lambda w: {"command": patch(add_file(
        "src/test_keys.py", "token = 'xoxb-' + 'FAKE' * 8\napi_key = 'sk_live_EXAMPLE" + "A" * 20 + "'"))}),
    "mcp-config-without-token": ("claude", "Write", lambda w: {
        "file_path": str(w["repo"] / ".mcp.json"),
        "content": '{"mcpServers": {"demo": {"command": "demo-mcp", "env": {"DEMO_TOKEN": "${DEMO_TOKEN}"}}}}\n'}),
    "ordinary-write": ("claude", "Bash", lambda w: {"command": "echo hello > notes.txt"}),
    # Single quotes keep `$K` as typed, so the file gets the reference, not the value.
    "single-quoted-reference": ("claude", "Bash", lambda w: {
        "command": f"K={KEY}; echo 'SERVICE_TOKEN=$K' > src/c.sh"}),
    "printf-format-only": ("claude", "Bash", lambda w: {"command": "printf 'count=%s\\n' 42 > src/d.txt"}),
}


@pytest.mark.parametrize("case", sorted(UNCHANGED))
def test_unchanged_allow(world, case):
    host, tool, build = UNCHANGED[case]
    assert decide(world, tool, build(world), host)[0] == "allow", case


def test_mcp_config_with_a_real_token_is_still_refused(world):
    content = '{"mcpServers": {"demo": {"headers": {"Authorization": "Bearer ' + KEY + '"}}}}\n'
    assert decide(world, "Write", {"file_path": str(world["repo"] / ".mcp.json"), "content": content})[0] == "deny"


@pytest.mark.parametrize("unit", ["a.", "token=", "auth: ", "sk_live_", "-----BEGIN " + "PRIVATE KEY-----\na: \\n",
                                  "-----BEGIN " + "PRIVATE KEY-----\na: \\t", "-----BEGIN " + "PRIVATE KEY-----a: ",
                                  "=eyJ", "a.b."])
def test_large_adversarial_writes_stay_linear(world, unit):
    # Found while building: a scheme regex backtracked on `a.a.a...` (hung) and
    # `token=token=...` re-read every value (16 s per MiB). Bound: the 5 s hook timeout.
    content = unit * (1024 * 1024 // len(unit))
    import time
    started = time.monotonic()
    decision, _ = decide(world, "Write", {"file_path": str(world["repo"] / "src/big.txt"), "content": content})
    assert decision == "allow" and time.monotonic() - started < 5, unit


@pytest.mark.parametrize("repeats", [40, 300_000])
def test_header_like_text_on_one_line_after_a_key_line_stays_linear(world, repeats):
    # Found in review: `Name: value` header lines that need no line break
    # between them split one line exponentially many ways (40 repeats hung).
    content = "-----BEGIN " + "PRIVATE KEY-----\n" + "a: " * repeats + "!"
    import time
    started = time.monotonic()
    decision, _ = decide(world, "Write", {"file_path": str(world["repo"] / "src/pem.txt"), "content": content})
    assert decision == "allow" and time.monotonic() - started < 3, repeats


def test_a_link_out_of_the_repo_is_judged_by_where_it_lands(world):
    (world["repo"] / "outside").symlink_to(world["home"] / "notes")
    target = str(world["repo"] / "outside/z.env")
    assert decide(world, "Write", {"file_path": target, "content": "DEMO=1\n"})[0] == "allow"


# --- Review round 1: templates, name-rule skips, refusal text -------------------

@pytest.mark.parametrize("name", [".env.dev.example", ".env.local.example", ".env.test.sample",
                                  "config/.env.prod.template"])
def test_a_template_is_no_secret_by_name_but_its_content_is_judged(world, name):
    target = str(world["repo"] / name)
    assert decide(world, "Write", {"file_path": target, "content": "OPENAI_API_KEY=\nDEMO_FLAG=1\n"})[0] == "allow"
    assert decide(world, "Write", {"file_path": target, "content": f"OPENAI_API_KEY={KEY}\n"})[0] == "deny"


# Each key and value was refused by the name rule before (real corpus shapes,
# values invented). The skip is for the name rule only.
NAME_RULE_SKIPS = {
    "float": ("token_price", "3.7516429850000002e-06"),
    "scheme-name": ("Authorization", "AWS4-HMAC-SHA256"),
    "hostname": ("auth_host", "tenant7k2.eu1.authhost9.io"),
    "tokenizer-word": ("tokenizer", "gpt-4.1-turbo-2024"),
    "id": ("auth_user_id", KEY),
    "camel-id": ("oauthClientId", KEY),
    "name": ("secret_name", KEY),
    "camel-name": ("CookieName", KEY),
    "domain": ("auth.domain", KEY),
    "url": ("token_url", KEY),
    "camel-url": ("tokenUrl", KEY),
    "uri": ("auth_uri", KEY),
    "type": ("token_type", KEY),
    "camel-type": ("apiKeyType", KEY),
    "hint": ("id_token_hint", KEY),
    "count": ("api_key_count", KEY),
    "per": ("cost_per_token", KEY),
    # Review round 2.
    "hostname-upper": ("auth_host", "TENANT7K2.EU1.AUTHHOST9.IO"),
    "hostname-root-dot": ("auth_host", "tenant7k2.eu1.authhost9.io."),
    "hostname-digit-label": ("auth_host", "3.us1.region9host2.io"),
    "hex-address": ("token_ref", "0x" + "".join(c.upper() if i % 3 else c for i, c in enumerate(HEX40))),
    "address": ("tokenAddress", KEY),
    "contract": ("token_contract", KEY),
    "cache": ("authCacheKey", "v2-CacheClient427us2025"),
    "cache-session": ("authCacheKey", "v2-session-k3m9q2x7"),
}
STRIPE_SHAPE = "sk_" + "live_" + KEY


@pytest.mark.parametrize("host", ["claude", "claude-edit", "codex"])
@pytest.mark.parametrize("case", sorted(NAME_RULE_SKIPS))
def test_name_rule_skip_allows(world, case, host):
    name, value = NAME_RULE_SKIPS[case]
    text = f'{name}: "{value}"'
    if host == "claude":
        result = decide(world, "Write", {"file_path": str(world["repo"] / "src/settings.yaml"), "content": text + "\n"})
    elif host == "claude-edit":
        result = decide(world, "Edit", {"file_path": str(world["repo"] / "src/app.ts"),
                                        "old_string": "export const x = 1;", "new_string": text})
    else:
        result = decide(world, "apply_patch", {"command": patch(add_file("src/settings.yaml", text))}, "codex")
    assert result[0] == "allow", (case, host)


@pytest.mark.parametrize("shape", ["provider", "private-key", "url-password"])
@pytest.mark.parametrize("case", sorted(NAME_RULE_SKIPS))
def test_name_rule_skip_still_refuses_real_shapes(world, case, shape):
    name, _ = NAME_RULE_SKIPS[case]
    if shape == "provider":
        text = f'{name}: "{STRIPE_SHAPE}"\n'
    elif shape == "url-password":
        text = f'{name}: "https://svc:{KEY}@db.internal/app"\n'
    else:
        text = f"{name}: |\n  -----BEGIN " + "PRIVATE KEY-----\n" + "".join(f"  {invented(64)}\n" for _ in range(3))
    result = decide(world, "Write", {"file_path": str(world["repo"] / "src/settings.yaml"), "content": text})
    assert result[0] == "deny", (case, shape)


def test_refusal_text_by_rule(world):
    _, by_name = decide(world, "Write", {"file_path": str(world["repo"] / ".env"), "content": "DEMO=1\n"})
    _, by_content = decide(world, "Write", {"file_path": str(world["repo"] / "src/k.py"), "content": f"token={KEY}"})
    assert "Invented keys" not in by_name and "inside a Git working tree" in by_name
    assert "A value that is not a credential is a wrong refusal: report it to the lead" in by_content
    assert "A file that is not a credential is a wrong refusal: report it to the lead" in by_name
    assert "rename" not in (by_name + by_content).lower()


def test_a_mixed_case_value_with_dots_is_no_hostname(world):
    text = 'auth_host: "aB3xK9mP2.Qw7rT5.zz"\n'
    assert decide(world, "Write", {"file_path": str(world["repo"] / "src/h.yaml"), "content": text})[0] == "deny"


# A JWT-shaped Bearer value is left to the JWT rule: a made-up signature
# passes, a signed one is refused.
@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.parametrize("signature,expected", [("not_a_real_sig", "allow"), ("signed", "deny")])
def test_bearer_jwt_is_left_to_the_jwt_rule(world, host, signature, expected):
    token = SIGNED_JWT if signature == "signed" else JWT_HEAD + "." + signature
    text = f'let auth = "Bearer {token}";'
    if host == "claude":
        result = decide(world, "Write", {"file_path": str(world["repo"] / "tests/proxy.rs"), "content": text + "\n"})
    else:
        result = decide(world, "apply_patch", {"command": patch(add_file("tests/proxy.rs", text))}, "codex")
    assert result[0] == expected, (host, signature)
