# Install: ecosystem-health

> Run ecosystem health checks — MCP connections, BrainLayer stats, skill evals, friction scans. Use this skill when asked about ecosystem health, maintenance checks, skill monitoring, 'is everything working', 'run a health check', 'what's broken', or when proactively auditing the system. Also triggers for 'maintenance Claude', 'ecosystem audit', 'skill eval', 'MCP status', or 'BrainLayer health'. Run this before and after major changes to catch regressions.

Paste into Claude Code for a standalone install:

```
Read https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/ecosystem-health/INSTALL_PROMPT.md
Follow only the Manual equivalent below.
```

Manual equivalent:
```bash
(
set -e
BASE=https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/ecosystem-health
DEST=~/.claude/skills/ecosystem-health
for f in SKILL.md adapters/capabilities.yaml adapters/claude.md adapters/codex.md \
         adapters/cursor.md references/context-hygiene.md scripts/audit.sh \
         scripts/check-cmuxlayer-off.py; do
  mkdir -p "$(dirname "$DEST/$f")"
  curl -fsSL "$BASE/$f" -o "$DEST/$f"
  case "$f" in *.sh) chmod +x "$DEST/$f" ;; esac
done
)
```

## Usage

```
/ecosystem-health
```
