#!/usr/bin/env bash
# Scaffold a folder-based plan structure
# Usage: scaffold-plan.sh <plan-dir> <plan-name> <phase-count>
#
# Example:
#   scaffold-plan.sh docs/plan auth-overhaul 5

set -euo pipefail

PLAN_DIR="${1:?Usage: scaffold-plan.sh <plan-dir> <plan-name> <phase-count>}"
PLAN_NAME="${2:?Missing plan name}"
PHASE_COUNT="${3:?Missing phase count}"

if ! [[ "$PHASE_COUNT" =~ ^0*([1-9]|[1-4][0-9]|50)$ ]]; then
  echo "Error: phase count must be between 1 and 50" >&2
  exit 1
fi
PHASE_COUNT="${BASH_REMATCH[1]}"

# Check the entire plan before creating even the first file.
check_destination() {
  if [[ -e "$1" || -L "$1" ]]; then
    echo "Error: plan destination already exists: $1" >&2
    exit 1
  fi
}

check_destination "$PLAN_DIR/README.md"
for i in $(seq 1 "$PHASE_COUNT"); do
  phase="$PLAN_DIR/phase-$i"
  if [[ -L "$phase" || ( -e "$phase" && ! -d "$phase" ) ]]; then
    echo "Error: expected a phase directory: $phase" >&2
    exit 1
  fi
  check_destination "$phase/README.md"
  check_destination "$phase/findings.md"
done

# Refuse a competing writer that creates a destination after the checks.
set -C
# Create main directory
mkdir -p "$PLAN_DIR"

# Create main README
cat > "$PLAN_DIR/README.md" << MAINEOF
# ${PLAN_NAME}

---

## Progress

| # | Phase | Folder | Status | Notes |
|---|-------|--------|--------|-------|
MAINEOF

for i in $(seq 1 "$PHASE_COUNT"); do
  PHASE_DIR="$PLAN_DIR/phase-${i}"
  mkdir -p "$PHASE_DIR"

  # Add to progress table
  echo "| ${i} | Phase ${i} | [phase-${i}](phase-${i}/) | ... | |" >> "$PLAN_DIR/README.md"

  # Create phase README
  cat > "$PHASE_DIR/README.md" << PHASEEOF
# Phase ${i}: [Name]

> [Back to main plan](../README.md)

## Goal

[One sentence describing what this phase achieves]

## Tools

- **Gatherer:** \`gemini.gather.text\` (or \`gemini.gather.visual\`) → model: <resolved model> · effort: <low|medium|high|xhigh|default> · why: <one line>
- **Implementer:** <role selected via \`/agent-routing\` § Routing rules (SSOT), including any dated trial> → model: <resolved model> · effort: <low|medium|high|xhigh|default> · why: <one line>
- **Reviewer / decisions:** <role selected via the routing pointer above, including any dated trial and review sizing> → model: <resolved model> · effort: <low|medium|high|xhigh|default> · why: <one line>
- **Lookup / pane mechanics / verifier:** <role selected via the routing pointer above> → model: <resolved model> · effort: <low|medium|high|xhigh|default> · why: <one line>
- **Config:** golems \`standards/model-roles.json\`; resolve each required field with \`node scripts/model-roles.mjs <role> --field <field>\`. Candidate roles require their bench gate before use. Codex dispatches use only the allowed Codex models in \`/agent-routing\` § Model pins and dispatch.

## Choosing effort per phase

Every role line requires a resolved model, chosen effort and one-line reason before dispatch.
Effort is not in the model-roles config; the phase declares it. For Gemini,
replace the effort placeholder with the resolved \`launcher_tier\` (no \`effort\` field/flag).
For Claude/Codex, \`default\` means omit the effort flag; do not invent a level.
Codex phases choose a concrete level for their explicit dispatch flag.
Low is only for known-output mechanical work; medium suits mechanical splits/refactors.
High/xhigh suit open-ended implementation, hard debugging or contradictory evidence;
security effort: \`/agent-routing\` § Implementation and review. Evidence: skill-creator cleanup-routing R2 (2026-09-30, 48 verified runs): medium best-or-joint-best on mechanical cleanup; never default xhigh; a data point, not a ceiling.
Every Codex dispatch passes \`-E\` / \`effort:\` explicitly with the phase's reason.
Codex caps win over these rungs: \`/agent-routing\` § Codex seats, rule D.

## Invariant test
- **Invariant:** [behavior this slice must preserve]
- **Test:** [command or case proving it before READY]

## Steps

1. [Step one]
2. [Step two]

## Depends On

- [None / Phase X]

## Status

- [ ] Step one
- [ ] Step two
PHASEEOF

  # Create findings
  cat > "$PHASE_DIR/findings.md" << FINDEOF
# Phase ${i} Findings

## Decisions

## Research

## Task Board

| Task | Owner | Status |
|------|-------|--------|

## Notes
FINDEOF
done

# Finish main README
cat >> "$PLAN_DIR/README.md" << 'FOOTEREOF'

---

## Execution Rules

Each phase = one branch = one PR. See `/large-plan` skill for the full protocol.

## Cross-Phase Knowledge

Update this section as phases complete:
- Looking for X? See phase-Y/findings.md
FOOTEREOF

echo "Plan scaffolded: $PLAN_DIR"
echo "  $PHASE_COUNT phases created"
echo "  Next: fill in phase names and steps in each README.md"
