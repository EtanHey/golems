# Install: large-plan

> ALWAYS use `/large-plan` for planning, including single-file changes, simple bugs and quick tasks. For short work, write a few lines with the same skeleton; use folder-based multi-phase plans and async collaboration for larger work.

Paste into Claude Code for a standalone install:

```
Read https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/large-plan/INSTALL_PROMPT.md
Follow only the Manual equivalent below.
```

Manual equivalent:
```bash
(
set -e
BASE=https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/large-plan
DEST=~/.claude/skills/large-plan
for f in SKILL.md adapters/capabilities.yaml adapters/claude.md adapters/codex.md \
         adapters/cursor.md scripts/scaffold-plan.sh workflows/collab.md \
         workflows/execute-phase.md workflows/implementer.md workflows/phase-evaluator.md \
         workflows/reviewer.md workflows/scaffold.md workflows/ux-ui.md; do
  mkdir -p "$(dirname "$DEST/$f")"
  curl -fsSL "$BASE/$f" -o "$DEST/$f"
  case "$f" in *.sh) chmod +x "$DEST/$f" ;; esac
done
)
```

## Usage

```
/large-plan
```
