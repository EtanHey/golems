# Install: 1password

> Use when managing secrets, credentials, API keys, or vault operations. Supports Environments (Beta) for .env mounting. Covers 1password, secrets, op, vault, migrate, credentials. NOT for: non-secret config (use regular config files).

Paste into Claude Code for a standalone install:

```
Read https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/1password/INSTALL_PROMPT.md
Follow only the Manual equivalent below.
```

Manual equivalent:
```bash
(
set -e
BASE=https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/1password
DEST=~/.claude/skills/1password
for f in SKILL.md scripts/migrate-env.sh scripts/scan-mcp-secrets.sh workflows/add-secret.md \
         workflows/list-secrets.md workflows/migrate-env.md workflows/migrate-mcp.md \
         workflows/troubleshoot.md workflows/use-environment.md; do
  mkdir -p "$(dirname "$DEST/$f")"
  curl -fsSL "$BASE/$f" -o "$DEST/$f"
  case "$f" in *.sh) chmod +x "$DEST/$f" ;; esac
done
)
```

## Usage

```
/1password
```
