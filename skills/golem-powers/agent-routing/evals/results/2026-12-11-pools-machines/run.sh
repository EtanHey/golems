#!/usr/bin/env bash
# A/B eval for the 2026-12-11 pool and two-Macs rules: branch SKILL.md vs master SKILL.md,
# recorded and judged through skill-creator's smoke harness on the API key (never the login).
#   run.sh <skill-creator checkout> <baseline SKILL.md> <first rep> <last rep>
# Writes rep<N>/<case>/ (smoke-spec.json + with/without legs) next to this script, then rejudges and replays.
# Result: DONE.txt (exit status per step). Success = every step exit 0 in DONE.txt; failure = a nonzero line.
set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
sc="${1:?skill-creator checkout}" base="${2:?baseline SKILL.md}" first="${3:-1}" last="${4:-2}"
cand="$here/../../../SKILL.md"
cli="$sc/scripts/smoke-harness-cli.js"
log="$here/DONE.txt"
for rep in $(seq "$first" "$last"); do
  for id in $(node -e 'for (const c of require(process.argv[1]).cases) console.log(c.id)' "$here/cases.json"); do
    out="$here/rep$rep/$id"; mkdir -p "$out"
    prompt="$(node -e 'const c=require(process.argv[1]).cases.find(c=>c.id===process.argv[2]); process.stdout.write(c.prompt)' "$here/cases.json" "$id")"
    node "$cli" record --skill "ar-$id" --prompt "$prompt" --out "$out" \
      --skill-file "$cand" --baseline-skill-file "$base" \
      --allowed-tools none --baseline-allowed-tools none \
      --model claude-opus-5-5 --effort medium --auth api-key \
      --max-budget-usd 0.6 --budget-usd 1.5 --smoke-usd 0.2 > "$out/record.log" 2>&1
    echo "rep$rep $id record exit=$?" >> "$log"
    node -e '
      const fs=require("fs"); const [cases,id,out,cand,base]=process.argv.slice(1);
      const c=require(cases).cases.find(c=>c.id===id);
      fs.writeFileSync(out+"/smoke-spec.json", JSON.stringify({
        skill:"ar-"+id, baselineSkill:"agent-routing@origin-master", prompt:c.prompt,
        note:"A/B: with = branch agent-routing SKILL.md ("+cand+"), without = master SKILL.md ("+base+").",
        without:"ar-"+id+".without.json", with:"ar-"+id+".with.json", assertions:c.assertions}, null, 2)+"\n");
    ' "$here/cases.json" "$id" "$out" "$cand" "$base"
    node "$cli" rejudge "$out/smoke-spec.json" --allowed-tools none --auth api-key > "$out/rejudge.log" 2>&1
    echo "rep$rep $id rejudge exit=$?" >> "$log"
    node "$cli" replay "$out/smoke-spec.json" > "$out/replay.log" 2>&1
    echo "rep$rep $id replay exit=$?" >> "$log"
  done
done
echo "ALL-DONE $(date -u +%FT%TZ)" >> "$log"
