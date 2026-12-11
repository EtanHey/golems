#!/usr/bin/env python3
"""Seeded era x mac sample and blind team folders; private mapping kept separately.

--teams is a JSON object mapping private team names to compositions. Team folders
contain only slices.json and questions.md. The caller must separately sandbox
fresh team threads: directory permissions cannot isolate agents sharing one UID.
"""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import random
import secrets
import sys


def sample(rows, centerpieces, fraction, seed):
    if not 0 < fraction <= 1:
        raise ValueError("fraction must be in (0,1]")
    by_id = {r.get("unit_id", r["session_id"]): r for r in rows}
    if len(by_id) != len(rows) or not rows:
        raise ValueError("inventory must have unique ids and be nonempty")
    if set(centerpieces) - by_id.keys():
        raise ValueError("centerpiece absent from inventory")
    strata = defaultdict(list)
    for row in rows:
        strata[(row["era"], row["mac"])].append(row.get("unit_id", row["session_id"]))
    rng = random.Random(seed)
    chosen = set(centerpieces)
    counts = []
    # Round up within each stratum: rare strata must survive even below 10%.
    for (era, mac), ids in sorted(strata.items()):
        ordered = sorted(ids)
        rng.shuffle(ordered)
        target = max(1, math.ceil(len(ids) * fraction))
        already = chosen.intersection(ids)
        chosen.update([i for i in ordered if i not in chosen][:max(0, target-len(already))])
        counts.append(dict(era=era, mac=mac, total=len(ids), selected=len(chosen.intersection(ids))))
    return dict(seed=seed, fraction=fraction, total=len(rows), selected=len(chosen),
                strata=counts, sessions=[by_id[i] for i in sorted(chosen)])


def layout(slices, teams, questions, out, lead_dir, seed):
    out, lead_dir = out.resolve(), lead_dir.resolve()
    if out == lead_dir or out in lead_dir.parents or lead_dir in out.parents:
        raise ValueError("lead directory must be outside the team tree")
    if not isinstance(teams, dict) or not teams:
        raise ValueError("teams must be a nonempty composition object")
    out.mkdir(parents=True, exist_ok=False)
    lead_dir.mkdir(parents=True, exist_ok=True)
    mapping = lead_dir / "codes.json"
    if mapping.exists():
        raise ValueError("codes.json already exists")
    codes = {}
    for name, composition in sorted(teams.items()):
        code = secrets.token_hex(12)
        while code in codes:
            code = secrets.token_hex(12)
        codes[code] = dict(name=name, composition=composition)
        folder = out / code
        folder.mkdir(mode=0o700)
        (folder / "slices.json").write_text(json.dumps({k: v for k, v in slices.items() if k != "seed"}, indent=2) + '\n')
        (folder / "questions.md").write_text(questions)
    (lead_dir / "slices.json").write_text(json.dumps(slices, indent=2) + '\n')
    with open(mapping, "x", opener=lambda path, flags: __import__('os').open(path, flags, 0o600)) as handle:
        json.dump(codes, handle, indent=2)
        handle.write('\n')
    return codes


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("inventory", type=Path)
    p.add_argument("--centerpieces", type=Path, help="JSON array of unit ids (session ids for legacy inventories)")
    p.add_argument("--fraction", type=float, default=.1)
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--teams", type=Path, required=True)
    p.add_argument("--questions", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True, help="new team root")
    p.add_argument("--lead-dir", type=Path, required=True)
    args = p.parse_args()
    try:
        rows = [json.loads(line) for line in args.inventory.read_text().splitlines() if line.strip()]
        centerpieces = json.loads(args.centerpieces.read_text()) if args.centerpieces else []
        slices = sample(rows, centerpieces, args.fraction, args.seed)
        codes = layout(slices, json.loads(args.teams.read_text()), args.questions.read_text(),
                       args.out, args.lead_dir, args.seed)
        print(f"selected={slices['selected']} total={slices['total']} teams={len(codes)}")
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"sample-slices: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
