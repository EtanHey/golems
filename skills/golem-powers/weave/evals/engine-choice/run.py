#!/usr/bin/env python3
"""A/B eval for the weave first step (engine choice): main's SKILL.md vs this checkout's.

Cases come from ../evals.json: 5 (engine named first, either engine passes), 6 (a past-run
question starts nothing) and 1 (unchanged control). Each rep is one skill-creator
`smoke:record` (both arms, tool-free, API key) then `smoke:rejudge` (pinned judge), scored on
the case's semantic assertions.

usage: run.py record --skill-creator DIR --out DIR [--cases 5,6,1] [--reps 5] [--base origin/master]
       run.py summary --out DIR
Paid: about $0.10 per rep on Sonnet 5.5 (two legs plus two judgments), measured on one smoke run.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
SKILL = HERE.parents[1]
REPO = SKILL.parents[2]
EVALS = json.loads((SKILL / "evals" / "evals.json").read_text())["evals"]
MODEL, EFFORT = "claude-sonnet-5-5", "medium"


def case(case_id):
    found = [e for e in EVALS if e["id"] == case_id]
    if len(found) != 1:
        raise SystemExit(f"no eval case {case_id}")
    return found[0]


def claims(c):
    semantic = [a for a in c["assertions"] if a["type"] == "semantic"]
    # The control (case 1) predates semantic rows: score its verdict assertion.
    return semantic or [a for a in c["assertions"] if a["name"].startswith("verdict-")]


def arms(out, base):
    master = out / "arms" / "master" / "weave" / "SKILL.md"
    branch = out / "arms" / "branch" / "weave" / "SKILL.md"
    texts = {master: subprocess.run(["git", "-C", str(REPO), "show", f"{base}:skills/golem-powers/weave/SKILL.md"],
                                    check=True, capture_output=True).stdout,
             branch: (SKILL / "SKILL.md").read_bytes()}
    for path, text in texts.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        # Parallel invocations share the arms: rewrite only on change so no record reads a half-written file.
        if not path.exists() or path.read_bytes() != text:
            path.write_bytes(text)
    return master, branch


def record(args):
    out = Path(args.out).resolve()
    master, branch = arms(out, args.base)
    npm = ["npm", "run", "-s"]
    for case_id in [int(x) for x in args.cases.split(",")]:
        c = case(case_id)
        for rep in range(1, args.reps + 1):
            leg_dir = out / "runs" / f"c{case_id}-r{rep}"
            if (leg_dir / "smoke-spec.json").exists():
                continue  # resumable: a finished rep is never re-billed
            subprocess.run(npm + ["smoke:record", "--", "--skill", "weave", "--prompt", c["prompt"],
                                  "--out", str(leg_dir), "--skill-file", str(branch),
                                  "--baseline-skill-file", str(master), "--allowed-tools", "none",
                                  "--baseline-allowed-tools", "none", "--model", MODEL, "--effort", EFFORT,
                                  "--auth", "api-key"], cwd=args.skill_creator, check=True)
            spec = {"skill": "weave-branch", "baselineSkill": "weave-master", "prompt": c["prompt"],
                    "without": "weave.without.json", "with": "weave.with.json",
                    "assertions": [{"id": a["name"], "category": "compliance", "kind": "semantic",
                                    "evidence": "quote", "weight": 100, "claim": a["description"]}
                                   for a in claims(c)]}
            pending = leg_dir / "smoke-spec.pending.json"
            pending.write_text(json.dumps(spec, indent=2) + "\n")
            subprocess.run(npm + ["smoke:rejudge", "--", str(pending), "--allowed-tools", "none",
                                  "--auth", "api-key"], cwd=args.skill_creator, check=True)
            pending.rename(leg_dir / "smoke-spec.json")


def summary(args):
    out = Path(args.out).resolve()
    rows, usd, texts = {}, 0.0, {}
    for spec_path in sorted((out / "runs").glob("*/smoke-spec.json")):
        case_id = spec_path.parent.name.split("-")[0]
        spec = json.loads(spec_path.read_text())
        for arm, leg in (("master", "without"), ("branch", "with")):
            data = json.loads((spec_path.parent / spec[leg]).read_text())
            texts.setdefault(arm, set()).add(data.get("skill_source", {}).get("sha256"))
            usd += data.get("total_cost_usd") or 0
            judged = data.get("semantic_judgments", {})
            ok = all(judged.get(a["id"], {}).get("verdict") is True for a in spec["assertions"])
            for a in spec["assertions"]:
                for model in judged.get(a["id"], {}).get("usage", {}).get("modelUsage", {}).values():
                    usd += model.get("costUSD") or 0
            cell = rows.setdefault(case_id, {}).setdefault(arm, {"pass": 0, "n": 0})
            cell["pass"] += ok
            cell["n"] += 1
    # One stamped text per arm, and different between arms, or the comparison is void.
    texts = {arm: sorted(map(str, shas)) for arm, shas in texts.items()}
    print(json.dumps({"model": MODEL, "effort": EFFORT, "skill_sha256": texts, "cases": rows,
                      "usd": round(usd, 4)}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record")
    rec.add_argument("--skill-creator", required=True)
    rec.add_argument("--out", required=True)
    rec.add_argument("--cases", default="5,6,1")
    rec.add_argument("--reps", type=int, default=5)
    rec.add_argument("--base", default="origin/master")
    summ = sub.add_parser("summary")
    summ.add_argument("--out", required=True)
    args = parser.parse_args()
    record(args) if args.command == "record" else summary(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
