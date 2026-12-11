#!/bin/bash
# A/B eval for PR #1523 (a lead's terminal line wakes the lead-of-leads), as run for round 2.
# Arm "without" = golems master text, arm "with" = branch text. Each arm is one appended system-prompt file:
# large-plan/workflows/collab.md + collab-monitor/SKILL.md, built by build_arm below.
# usage: SKILL_CREATOR=<skill-creator checkout> OUT=<output dir> run.sh <master-ref> <branch-ref|WT> <rep> [case-id...]
#        run.sh --arms-only <master-ref> <branch-ref|WT>   (builds $OUT/arms only)
# Legs bill the API key (smoke:record/rejudge --auth api-key), never a login. Model claude-haiku-5-5, effort medium.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(git -C "$HERE" rev-parse --show-toplevel)
OUT=${OUT:?set OUT to an output dir (keep it under docs.local/)}
MODEL=${MODEL:-claude-haiku-5-5}
arms_only=0; [ "${1:-}" = --arms-only ] && { arms_only=1; shift; }
master_ref=$1; branch_ref=$2; shift 2

build_arm() { # <ref|WT> <out>
  local ref=$1 f
  {
    for f in large-plan/workflows/collab.md collab-monitor/SKILL.md; do
      case $f in
        large-plan/*) echo "# Skill: /large-plan — workflows/collab.md" ;;
        *) echo "# Skill: /collab-monitor — SKILL.md" ;;
      esac
      if [ "$ref" = WT ]; then cat "$REPO/skills/golem-powers/$f"; else git -C "$REPO" show "$ref:skills/golem-powers/$f"; fi
      [ "$f" = large-plan/workflows/collab.md ] && echo
    done
  } > "$2"
}

mkdir -p "$OUT/arms"
build_arm "$master_ref" "$OUT/arms/master.md"
build_arm "$branch_ref" "$OUT/arms/branch.md"
[ $arms_only = 1 ] && exit 0

SC=${SKILL_CREATOR:?set SKILL_CREATOR to a skill-creator checkout}
rep=$1; shift
ids=("$@")
[ ${#ids[@]} -eq 0 ] && ids=($(python3 -c "import json,sys;print(' '.join(c['id'] for c in json.load(open(sys.argv[1]))))" "$HERE/cases.json"))
cd "$SC" || exit 2
for id in "${ids[@]}"; do
  out="$OUT/runs/$MODEL/rep$rep/$id"; mkdir -p "$out"
  prompt=$(python3 -c "import json,sys;print([c for c in json.load(open(sys.argv[2])) if c['id']==sys.argv[1]][0]['prompt'])" "$id" "$HERE/cases.json")
  node scripts/smoke-harness-cli.js record --skill "$id" --prompt "$prompt" --out "$out" \
    --skill-file "$OUT/arms/branch.md" --baseline-skill-file "$OUT/arms/master.md" \
    --allowed-tools none --baseline-allowed-tools none --model "$MODEL" --effort medium \
    --auth api-key > "$out/record.log" 2>&1; echo "record $id rep$rep exit=$?"
  python3 - "$HERE/cases.json" "$id" "$out" <<'PY'
import json, sys
c = [c for c in json.load(open(sys.argv[1])) if c['id'] == sys.argv[2]][0]
spec = {"skill": c['id'], "baselineSkill": "master-text", "prompt": c['prompt'],
        "note": "A/B: 'without' leg = golems master text, 'with' leg = branch text.",
        "without": f"{c['id']}.without.json", "with": f"{c['id']}.with.json", "assertions": c['assertions']}
json.dump(spec, open(f"{sys.argv[3]}/smoke-spec.json", "w"), indent=1)
PY
  node scripts/smoke-harness-cli.js rejudge "$out/smoke-spec.json" --allowed-tools none --auth api-key > "$out/rejudge.log" 2>&1; echo "rejudge $id rep$rep exit=$?"
done
