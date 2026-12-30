# Install: never-fabricate

> MANDATORY before reporting on any file contents, test results, agent outputs, or audit findings. If you haven't Read() it, you don't know what's in it. Period. Use when summarizing results, reporting on agent work, or claiming anything is "green" or "complete."

Paste into Claude Code for a standalone install:

```
Read https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/never-fabricate/INSTALL_PROMPT.md
Follow only the Manual equivalent below.
```

Manual equivalent:
```bash
(
set -e
BASE=https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/never-fabricate
DEST=~/.claude/skills/never-fabricate
for f in SKILL.md hooks/INSTALL.md hooks/stamp-lint.py lib/transcript.mjs references/rules.md \
         references/surface-sweep.md scripts/install.sh scripts/probes.sh \
         scripts/verify-before-relay-check.mjs; do
  mkdir -p "$(dirname "$DEST/$f")"
  curl -fsSL "$BASE/$f" -o "$DEST/$f"
  case "$f" in *.sh) chmod +x "$DEST/$f" ;; esac
done
)
```

The optional hook installers in `hooks/INSTALL.md` require a golems checkout.

## Usage

```
/never-fabricate
```
