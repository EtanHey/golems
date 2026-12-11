#!/usr/bin/env bash
# A/B eval for the 2026-12-11 pool and two-Macs rules: branch SKILL.md vs master SKILL.md,
# recorded and judged through skill-creator's smoke harness on the API key (never the login).
#   run.sh <skill-creator checkout> <baseline SKILL.md> <first rep> <last rep> <log dir> [case id]
# With a case id, only that case runs (used to add the both-windows Monday case after the first full run).
# Writes rep<N>/<case>/ (smoke-spec.json + with/without legs) next to this script: the only files replay needs.
# Logs (record/rejudge/replay output and the step ledger DONE.txt) go to <log dir>, outside the committed tree.
# Before replay, every leg is scrubbed: per-user temp paths -> <tmp>, ids -> <id>, $HOME -> ~, the checkout -> <checkout>.
# Result: <log dir>/DONE.txt. record and rejudge must exit 0. replay exits 1 with "verdict=FLAG FOR HUMAN" on a case
# where both arms score the same (a control or non-discriminating case): that is the replay gate's expected verdict.
set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
sc="${1:?skill-creator checkout}" base="${2:?baseline SKILL.md}" first="${3:-1}" last="${4:-2}" logs="${5:?log dir}" only="${6:-}"
cand="$here/../../../SKILL.md"
cli="$sc/scripts/smoke-harness-cli.js"
checkout="$(git -C "$here" rev-parse --show-toplevel)"
mkdir -p "$logs"; log="$logs/DONE.txt"
for rep in $(seq "$first" "$last"); do
  for id in $(node -e 'for (const c of require(process.argv[1]).cases) console.log(c.id)' "$here/cases.json"); do
    [ -n "$only" ] && [ "$id" != "$only" ] && continue
    out="$here/rep$rep/$id" l="$logs/rep$rep-$id"; mkdir -p "$out"
    prompt="$(node -e 'const c=require(process.argv[1]).cases.find(c=>c.id===process.argv[2]); process.stdout.write(c.prompt)' "$here/cases.json" "$id")"
    node "$cli" record --skill "ar-$id" --prompt "$prompt" --out "$out" \
      --skill-file "$cand" --baseline-skill-file "$base" \
      --allowed-tools none --baseline-allowed-tools none \
      --model claude-opus-5-5 --effort medium --auth api-key \
      --max-budget-usd 0.6 --budget-usd 1.5 --smoke-usd 0.2 > "$l.record.log" 2>&1
    echo "rep$rep $id record exit=$?" >> "$log"
    node -e '
      const fs=require("fs"); const [cases,id,out]=process.argv.slice(1);
      const c=require(cases).cases.find(c=>c.id===id);
      fs.writeFileSync(out+"/smoke-spec.json", JSON.stringify({
        skill:"ar-"+id, baselineSkill:"agent-routing@origin-master", prompt:c.prompt,
        note:"A/B: with = branch agent-routing SKILL.md, without = origin/master SKILL.md (commits in RESULTS.md).",
        without:"ar-"+id+".without.json", with:"ar-"+id+".with.json", assertions:c.assertions}, null, 2)+"\n");
    ' "$here/cases.json" "$id" "$out"
    node "$cli" rejudge "$out/smoke-spec.json" --allowed-tools none --auth api-key > "$l.rejudge.log" 2>&1
    echo "rep$rep $id rejudge exit=$?" >> "$log"
    node -e '
      const fs=require("fs"); const [out,home,checkout,tmp]=process.argv.slice(1);
      const esc=s=>s.replace(/[.*+?^${}()|[\]\\]/g,"\\$&");
      for (const f of fs.readdirSync(out).filter(f=>f.endsWith(".json"))) {
        let s=fs.readFileSync(out+"/"+f,"utf8");
        if (tmp) s=s.split(tmp.replace(/\/$/,"")).join("<tmp>");
        s=s.replace(/(?:\/private)?\/var\/folders\/[^\/"\s]+\/[^\/"\s]+\/T/g,"<tmp>")
           .replace(/-private-var-folders-.+?-T-/g,"-<tmp>-")
           .replace(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi,"<id>")
           .split(checkout).join("<checkout>").split(home).join("~")
           .replace(/~\/Gits\/golems\/\.worktrees\/[^\/"\s]+/g,"<checkout>");
        fs.writeFileSync(out+"/"+f,s);
      }
    ' "$out" "$HOME" "$checkout" "${TMPDIR:-}"
    node "$cli" replay "$out/smoke-spec.json" > "$l.replay.log" 2>&1
    echo "rep$rep $id replay exit=$?" >> "$log"
  done
done
echo "ALL-DONE $(date -u +%FT%TZ)" >> "$log"
