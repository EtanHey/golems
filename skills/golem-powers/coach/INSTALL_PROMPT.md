# Install: coach

> Life admin assistant for health/habits, recruiting/jobs, freelancing/contracts, Israeli law, outreach/networking, and scheduling. Use when discussing daily planning, schedule creation, habit tracking, configured wearable data, job hunting, freelance contracts, Israeli business law, client management, or outreach emails. Also triggers for any conversation that references past coaching sessions or personal context that needs memory recall. Even seemingly simple requests ("build me a schedule", "check my wearable") benefit from this skill because coachClaude's value comes from persistent memory and accumulated context about the user's life, habits, and goals.

Paste into Claude Code for a standalone install:

```
Read https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/coach/INSTALL_PROMPT.md
Follow only the Manual equivalent below.
```

Manual equivalent:
```bash
(
set -e
BASE=https://raw.githubusercontent.com/EtanHey/golems/master/skills/golem-powers/coach
DEST=~/.claude/skills/coach
for f in SKILL.md adapters/capabilities.yaml adapters/claude.md adapters/codex.md \
         agents/coach-mail.md references/handoff-template.md references/hebrew-style.md \
         references/israel-business.md references/scheduling-rules.md workflows/admin.md \
         workflows/freelance.md workflows/handoff.md workflows/health.md \
         workflows/recruit.md; do
  mkdir -p "$(dirname "$DEST/$f")"
  curl -fsSL "$BASE/$f" -o "$DEST/$f"
done
)
```

## Usage

```
/coach
```

## Kickoff Template (paste into a new coach session)

Use this minimal prompt to start any new coach session — it defers to `SKILL.md` Cardinal Rule 0 for the actual boot logic, so updates to the skill propagate without you needing to edit the kickoff text:

```
[coach] Boot — execute Cardinal Rule 0 from SKILL.md before responding.

Today is $(date '+%A %Y-%m-%d').

After Step 0a-0c, greet me per the Boot Protocol output contract — one-line handoff summary + next concrete action, OR explicit "no handoff found" disclosure.
```

**Do NOT hand-roll boot prompts with hardcoded `brain_search` queries.** Historical kickoff prompts (e.g. `brain_search("coach handoff pending items")`) are too generic to surface date-anchored handoff chunks and will boot the agent blind. If the boot queries need to change, edit `SKILL.md` Cardinal Rule 0 — never edit the kickoff prompt.
