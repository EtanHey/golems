# Install: golem-install

> Set up the golems ecosystem for the first time on a new machine. Checks CLI dependencies, wires MCP servers, creates skill symlinks, runs the role-aware fresh-machine wizard, and lists installed skills. Use when: "set up golems", "install golems", "new machine setup", "wire skills", "wizard", "list my skills". NOT for daily usage.

## Skill Paths by CLI

| CLI | Skill directory |
|-----|----------------|
| **Claude Code** | `~/.claude/skills/` |
| **Codex** | `~/.agents/skills/` (symlinked from `~/.codex/skills/`) |
| **Cursor / Gemini** | `~/.agents/skills/` |

## Wizard Bundle (no clone)

For Codex, Cursor or Gemini, change `DEST` to `~/.agents/skills/golem-install`.
The optional work-machine tier installer requires a full checkout.
For Codex, run this afterwards; it changes nothing when Codex already sees the skill:

```bash
mkdir -p ~/.codex/skills
[ -e ~/.codex/skills/golem-install ] || ln -s ~/.agents/skills/golem-install ~/.codex/skills/golem-install
```

Paste into Claude Code for a standalone install:

```
Read https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/golem-install/INSTALL_PROMPT.md
Follow only the Manual equivalent below.
```

Manual equivalent:
```bash
(
set -e
RAW=https://raw.githubusercontent.com/EtanHey/golems/master
BASE=$RAW/skills/golem-powers/golem-install
DEST=~/.claude/skills/golem-install
for f in SKILL.md references/list-skills.md references/wizard.md scripts/check-deps.sh \
         scripts/cleanup-legacy-commands.sh scripts/codex-env-scrub.mjs \
         scripts/install-codex-config.mjs scripts/install-deps.sh scripts/install-python.sh \
         scripts/lint-skill-catalog.sh scripts/python-requirements.txt scripts/repo-action.mjs \
         scripts/repoint-skills.mjs scripts/validate.sh scripts/vendor-skills.mjs \
         scripts/wizard-preflight.sh work-machine/GUIDE.md \
         work-machine/company-reader/PROMPT.md work-machine/company-reader/REPORT-TEMPLATE.md \
         work-machine/editions/large-plan-lite/SKILL.md \
         work-machine/editions/never-fabricate-work/SKILL.md \
         work-machine/editions/pr-loop-lite/SKILL.md work-machine/hooks/git-guardian.mjs \
         work-machine/hooks/git-guardian.samples.json work-machine/hooks/heredoc-guard.mjs \
         work-machine/hooks/heredoc-guard.samples.json work-machine/hooks/secret-read-guard.mjs \
         work-machine/hooks/secret-read-guard.samples.json work-machine/install.mjs \
         work-machine/tiers.json work-machine/windows-programs.md workflows/check-deps.md \
         workflows/install-deps.md workflows/setup-symlinks.md workflows/setup-tokens.md \
         workflows/validate.md workflows/wire-project.md workflows/wizard-setup.md \
         workflows/work-machine.md; do
  mkdir -p "$(dirname "$DEST/$f")"
  curl -fsSL "$BASE/$f" -o "$DEST/$f"
  case "$f" in *.sh|scripts/install-codex-config.mjs|scripts/repoint-skills.mjs|scripts/repo-action.mjs) chmod +x "$DEST/$f" ;; esac
done
for f in scripts/model-roles.mjs scripts/ci/check-model-role-drift.mjs \
         standards/model-roles.json standards/model-roles.schema.json config/codex/config.toml \
         config/codex/agents/recon.toml config/codex/agents/packet.toml release-gate.json; do
  mkdir -p "$(dirname "$DEST/$f")"
  curl -fsSL "$RAW/$f" -o "$DEST/$f"
done
)
```

## Usage

| CLI | Invocation |
|-----|-----------|
| Claude Code | `/golem-install` |
| Codex | `$golem-install` or mention it in the task |
| Cursor / Gemini | Reference the skill by name in your prompt |
