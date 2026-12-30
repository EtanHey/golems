# Install: coderabbit

> Use when reviewing uncommitted changes, preparing PRs, requesting or receiving code review, handling reviewer comments, checking security/secrets/a11y/code quality, or deciding whether to accept or reject reviewer feedback. Runs AI review via CLI and covers review triage, false-positive pushback, red/blue team profiles, PR-ready gates. NOT for: runtime debugging or test execution.

Paste into Claude Code for a standalone install:

```
Read https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/coderabbit/INSTALL_PROMPT.md
Follow only the Manual equivalent below.
```

Manual equivalent:
```bash
(
set -e
BASE=https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/coderabbit
DEST=~/.claude/skills/coderabbit
for f in SKILL.md checks/disposition_lint.py checks/disposition_lint_cli.py \
         checks/fixtures/green-disposition.md checks/fixtures/red-disposition.md \
         checks/tests/test_disposition_lint.py references/blue-team-prompt.md \
         references/red-team-prompt.md scripts/accessibility.sh scripts/pr-ready.sh \
         scripts/review-output.sh scripts/review.sh scripts/secrets.sh scripts/security.sh \
         workflows/accessibility.md workflows/blue-team.md workflows/pr-ready.md \
         workflows/red-team.md workflows/review.md workflows/secrets.md \
         workflows/security.md workflows/verify.md; do
  mkdir -p "$(dirname "$DEST/$f")"
  curl -fsSL "$BASE/$f" -o "$DEST/$f"
  case "$f" in *.sh) chmod +x "$DEST/$f" ;; esac
done
)
```

## Usage

```
/coderabbit
```
