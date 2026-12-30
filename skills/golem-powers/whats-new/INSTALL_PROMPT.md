# Installing /whats-new

## Quick Install

The skill is already available if you have golem-powers skills symlinked to `~/.claude/skills/`.

Paste into Claude Code for a standalone install:

```
Read https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/whats-new/INSTALL_PROMPT.md
Follow only the Manual equivalent below.
```

Manual equivalent:
```bash
(
set -e
BASE=https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/whats-new
DEST=~/.claude/skills/whats-new
for f in SKILL.md references/changelog-sources.md references/products-and-targets.md; do
  mkdir -p "$(dirname "$DEST/$f")"
  curl -fsSL "$BASE/$f" -o "$DEST/$f"
done
)
```

## Dependencies

- **exa MCP server** -- for fetching changelogs (required)
- **brainlayer MCP server** -- for storing findings and checking last review (required)
- **claude CLI** -- `claude --version` for current version detection

## First Run

```
/whats-new
```

The first run will have no prior review baseline, so it shows the last 2-3 Claude Code versions and the latest Wispr Flow release.
