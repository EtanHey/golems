# Install: figma-loop

> Iterative Figma-to-implementation pixel-perfect verification loop. Use when implementing or refining UI from Figma designs. Drills on screenshots, comparing Figma vs implementation, fixing one thing at a time until 3 consecutive checks pass. Covers figma iteration, pixel perfect, design verification, ui drilling, figma comparison. NOT for: fetching Figma specs only (use figma-workflow docs), creating new components from scratch without a reference design.

Paste into Claude Code for a standalone install:

```
Read https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/figma-loop/INSTALL_PROMPT.md
Follow only the Manual equivalent below.
```

Manual equivalent:
```bash
(
set -e
BASE=https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/figma-loop
DEST=~/.claude/skills/figma-loop
for f in SKILL.md scripts/check.sh workflows/check.md workflows/iterate.md workflows/setup.md; do
  mkdir -p "$(dirname "$DEST/$f")"
  curl -fsSL "$BASE/$f" -o "$DEST/$f"
  case "$f" in *.sh) chmod +x "$DEST/$f" ;; esac
done
)
```

## Usage

```
/figma-loop
```
