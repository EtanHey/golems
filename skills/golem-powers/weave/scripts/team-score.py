#!/usr/bin/env python3
"""Citation overlap scoring. Cost is observed pool percentage delta, never dollars.

Team folders contain findings.jsonl and optional metrics.json:
{before: "usage-before.json", after: "usage-after.json", pool: "codex",
 started_at: <ISO>, ended_at: <ISO>}. Paths are relative to the team folder.
"""
import argparse
from datetime import datetime
import json
import random
import secrets
from pathlib import Path
import sys
from batch_runner import pool_reading


def citation(row):
    start, end = row["line_start"], row["line_end"]
    if type(start) is not int or type(end) is not int or not 1 <= start <= end:
        raise ValueError("invalid citation range")
    return str(Path(row["source_path"]).resolve()), start, end


def score(teams, seed=None):
    seed = secrets.randbits(32) if seed is None else seed
    records = [(team, row) for team, rows in sorted(teams.items()) for row in rows]
    cites = [citation(row) for _, row in records]
    parents = list(range(len(records)))
    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i
    for i, (source, start, end) in enumerate(cites):
        for j in range(i):
            other, lo, hi = cites[j]
            if source == other and start <= hi and lo <= end:
                parents[root(i)] = root(j)
    groups = {}
    for i, (team, row) in enumerate(records):
        groups.setdefault(root(i), []).append((team, row))
    findings, blind = [], []
    counts = {team: dict(finding_count=0, unique_count=0) for team in teams}
    for number, group in enumerate(groups.values(), 1):
        found = sorted({team for team, _ in group})
        kind = "found-by-all" if len(found) == len(teams) else "found-by-one-team-only" if len(found) == 1 else "found-by-some"
        findings.append(dict(id=number, teams=found, classification=kind,
                             citations=[dict(source_path=r["source_path"], line_start=r["line_start"],
                                             line_end=r["line_end"]) for _, r in group]))
        for team in found:
            counts[team]["finding_count"] += 1
            counts[team]["unique_count"] += len(found) == 1
        if len(found) == 1:
            # Whitelist evidence fields; do not leak team-coded ids or metadata.
            evidence = [{k: row[k] for k in ("claim", "quote", "source_path", "line_start", "line_end", "ts", "pr")
                         if k in row} for _, row in group]
            blind.append(evidence)
    random.Random(seed).shuffle(blind)
    blind = [dict(id=f"adjudication-{i}", **evidence[0], evidence=evidence)
             for i, evidence in enumerate(blind, 1)]
    return dict(findings=findings, teams=counts, adjudication_seed=seed), blind


def metrics(folder):
    result = dict(cost_pct=None, wall_seconds=None, cost_state="UNCHECKED")
    if not (folder / "metrics.json").exists():
        return result
    row = json.loads((folder / "metrics.json").read_text())
    try:
        before = pool_reading(folder / row["before"], row["pool"], 100, max_age=None)
        after = pool_reading(folder / row["after"], row["pool"], 100, max_age=None)
        delta = after["pct"] - before["pct"]
        if before["resets_at"] == after["resets_at"] and delta >= 0:
            result.update(cost_pct=delta, cost_state="OBSERVED")
        else:
            result["cost_state"] = "RESET_OR_WINDOW_CHANGED"
    except (OSError, KeyError, ValueError, TypeError):
        pass
    try:
        elapsed = (datetime.fromisoformat(row["ended_at"].replace("Z", "+00:00")) -
                   datetime.fromisoformat(row["started_at"].replace("Z", "+00:00"))).total_seconds()
        if elapsed >= 0:
            result["wall_seconds"] = elapsed
    except (KeyError, ValueError, TypeError):
        pass
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seed", type=int, help="blind shuffle seed (default: independent random 32-bit seed)")
    p.add_argument("--teams-dir", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True, help="lead-only output directory")
    args = p.parse_args()
    try:
        folders = sorted(p for p in args.teams_dir.iterdir() if p.is_dir())
        if len(folders) < 2:
            raise ValueError("scoring needs at least two team folders")
        teams = {}
        for folder in folders:
            # A missing file is an incomplete team, never a zero-findings team.
            rows = [json.loads(line) for line in (folder / "findings.jsonl").read_text().splitlines() if line.strip()]
            for row in rows:
                source = Path(row["source_path"])
                row["source_path"] = str((source if source.is_absolute() else folder / source).resolve())
            teams[folder.name] = rows
        result, blind = score(teams, args.seed)
        for folder in folders:
            result["teams"][folder.name].update(metrics(folder))
        if any(code in json.dumps(blind) for code in teams):
            raise ValueError("team identity in adjudication evidence; use neutral citations and text")
        root, out = args.teams_dir.resolve(), args.out.resolve()
        if root == out or root in out.parents:
            raise ValueError("score output must be outside the team tree")
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "scores.json").write_text(json.dumps(result, indent=2) + '\n')
        (args.out / "adjudicate.jsonl").write_text(''.join(json.dumps(r) + '\n' for r in blind))
        table = ["| Team | Findings | Unique | Pool used delta (pp) | Seconds |", "|---|---:|---:|---:|---:|"]
        for team, row in result["teams"].items():
            table.append(f"| {team} | {row['finding_count']} | {row['unique_count']} | {row['cost_pct'] if row['cost_pct'] is not None else 'UNCHECKED'} | {row['wall_seconds'] if row['wall_seconds'] is not None else 'UNCHECKED'} |")
        (args.out / "scores.md").write_text('\n'.join(table) + '\n')
        print(f"teams={len(teams)} findings={len(result['findings'])} adjudicate={len(blind)}")
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"team-score: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
