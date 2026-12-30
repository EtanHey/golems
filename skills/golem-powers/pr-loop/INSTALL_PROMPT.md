# Install: pr-loop

> The complete PR loop — branch, implement, test, commit, push, PR, WAIT FOR REVIEW, fix, merge, cleanup (ending in a CLEANUP RECEIPT). Includes PR creation and review comment fetching. Use whenever creating a PR or finishing work. This is NOT optional. Every change goes through this loop. No exceptions.

Paste into Claude Code for a standalone install:

```
Read https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/pr-loop/INSTALL_PROMPT.md
Follow only the Manual equivalent below.
```

Manual equivalent:
```bash
(
set -e
BASE=https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/pr-loop
DEST=~/.claude/skills/pr-loop
for f in SKILL.md adapters/capabilities.yaml adapters/claude.md adapters/codex.md \
         references/dispatch-and-handoffs.md references/full-stop.md \
         references/github-identity.md references/merge-and-verification.md \
         references/pr-creation.md references/proof-validity.md references/review-loop.md \
         references/ui-review-checklist.md scripts/visible-markdown.mjs \
         scripts/visual-proof-check.mjs scripts/visual-proof-globs.json; do
  mkdir -p "$(dirname "$DEST/$f")"
  curl -fsSL "$BASE/$f" -o "$DEST/$f"
done
)
```

## Usage

```
/pr-loop
```
