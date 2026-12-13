#!/usr/bin/env python3
"""weave-ledger.py — the weave's action-ledger + conversion-to-change metric.

The weave's defining feature is NOT the fan-out — it is the ledger that makes
token-waste impossible to hide. Every finding a weave produces gets a
*disposition*; this script aggregates per-session findings JSONL into one
ledger and computes the only metric that matters:

    conversion-to-change = (findings that became a real change) / (actionable findings)

A weave with 0% conversion is token-burn dressed up as diligence, and this
script is what surfaces that instead of letting "we produced N nice docs"
masquerade as progress.

Derived from the 2026-05-29 harness `aggregate_ledger.py`, generalized:
  - parameterized --findings-dir / --out-dir (no hardcoded run path)
  - canonical disposition vocabulary + conversion classification
  - enforces "route EVERY finding to a disposition" (flags missing/unreasoned)
  - optional --tokens for cost-per-converted-finding (the worth-it number)

Input: a directory of `*.jsonl` files, one finding object per line:
  {"id","title","detail","evidence","type","track","disposition","importance","recurring"}
  (empty files are valid — a mined session that yielded nothing.)

Usage:
  python3 weave-ledger.py --findings-dir DIR [--out-dir DIR]
                          [--title "Weave Action-Ledger — DATE"]
                          [--tokens N] [--strict] [--offline gh-answers.json]
  python3 weave-ledger.py rescore --rows ROWS.jsonl [LATE.jsonl ...]
                          --landings LANDINGS.jsonl --out DIR
                          [--offline gh-answers.json]
"""
from __future__ import annotations

import argparse
import collections
import glob
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Canonical disposition vocabulary. Each maps to a conversion class.
#   converged  = became a real change (counts toward conversion-to-change)
#   proposed   = routed change without verified landing evidence
#   open       = in flight or invalid landing evidence
#   dropped    = consciously not pursued — explicit `reason` REQUIRED
#   confirm    = validated good behavior ("what-worked") — not a change, excluded
#                from the conversion denominator (you can't "convert" a confirmation)
DISPOSITION_CLASS = {
    "MERGED-PR": "converged",
    "PR-FILED": "proposed",
    "PR-FIX": "proposed",
    "SKILL-NEW": "proposed",
    "SKILL-EDIT": "proposed",
    "DEEP-RESEARCH": "open",
    "FOLLOW-UP": "open",
    "FOLLOW-UP-FILED": "open",
    "REJECTED": "dropped",
    "PARKED": "dropped",
    "DUPLICATE": "dropped",
    "KEEP": "confirm",
}
KNOWN_DISPOSITIONS = sorted(DISPOSITION_CLASS)

# Tracks seed the gen-10 large-plan lanes; "cross-cutting" is the catch-all.
TRACKS = [
    "cmuxLayer", "BrainLayer", "VoiceLayer", "MCL", "MCP-layer",
    "WhatsApp-alert", "skill-creator", "dashboard", "plans", "collab",
    "cross-cutting",
]


def load_findings(find_dir: str):
    rows, malformed, files, empty = [], 0, 0, 0
    for fp in sorted(glob.glob(os.path.join(find_dir, "*.jsonl"))):
        files += 1
        had_content = False
        with open(fp, errors="replace") as fh:
            for ln in fh:
                ln = ln.strip()
                if not ln:
                    continue
                had_content = True
                try:
                    o = json.loads(ln)
                except Exception:
                    malformed += 1
                    continue
                o.setdefault("track", "cross-cutting")
                o.setdefault("disposition", "FOLLOW-UP")
                o.setdefault("importance", 5)
                o.setdefault("type", "unknown")
                o.setdefault("recurring", False)
                o["_src_file"] = os.path.basename(fp)
                rows.append(o)
        if not had_content:
            empty += 1
    return rows, malformed, files, empty


def dedup(rows):
    """Dedup by (track, normalized title first 50 chars); keep highest importance."""
    seen = {}
    for r in rows:
        key = (r.get("track"), (r.get("title", "")[:50]).lower().strip())
        if key not in seen or r.get("importance", 0) > seen[key].get("importance", 0):
            seen[key] = r
    return list(seen.values())


def conversion_class(disp: str) -> str:
    return DISPOSITION_CLASS.get(disp, "open")


DEFINITION_CHANGED = "2026-12-13"


def final_disposition(row):
    return row.get("fable_final_disposition") or row.get("disposition")


def text_present(value):
    return isinstance(value, str) and bool(value.strip())


class LandingVerifier:
    """Read-only, one lookup per unique PR, with bounded concurrent gh requests.

    Offline JSON is a map from PR URL to its recorded gh state/mergeCommit answer.
    A missing offline answer never falls through to the network.
    """

    def __init__(self, rows, offline=None):
        urls = set()
        for row in rows:
            landed = row.get("landed")
            if isinstance(landed, dict) and text_present(landed.get("pr_url")):
                urls.add(landed["pr_url"])
        if offline is not None:
            with open(offline) as fh:
                recorded = json.load(fh)
            if not isinstance(recorded, dict):
                raise ValueError("offline JSON must map PR URLs to gh answers")
            self.answers = {url: recorded.get(url, {"error": "missing offline PR answer"})
                            for url in urls}
        else:
            with ThreadPoolExecutor(max_workers=4) as pool:
                self.answers = dict(zip(sorted(urls), pool.map(self.lookup, sorted(urls))))

    @staticmethod
    def lookup(url):
        try:
            result = subprocess.run(
                ["gh", "pr", "view", url, "--json", "state,mergeCommit"],
                capture_output=True, text=True, timeout=30,
            )
            if result.returncode:
                return {"error": "gh pr view failed"}
            return json.loads(result.stdout)
        except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
            return {"error": f"PR lookup failed: {type(exc).__name__}"}

    def verify(self, row, evidence_dir):
        """Return (verified, reason); absent evidence is distinct from bad evidence."""
        errors = []
        if "landed" in row:
            landed = row["landed"]
            if not isinstance(landed, dict) or not all(
                text_present(landed.get(key)) for key in ("pr_url", "merge_sha")
            ):
                errors.append("landed requires pr_url and merge_sha")
            else:
                answer = self.answers.get(landed["pr_url"])
                if not isinstance(answer, dict):
                    errors.append("invalid PR answer")
                elif answer.get("error"):
                    errors.append(str(answer["error"]))
                elif answer.get("state") != "MERGED":
                    errors.append(f"PR state is {answer.get('state', 'missing')}, not MERGED")
                else:
                    commit = answer.get("mergeCommit")
                    oid = commit.get("oid") if isinstance(commit, dict) else None
                    if oid and oid == landed["merge_sha"]:
                        return True, "verified merged PR and merge SHA"
                    errors.append("PR merge SHA mismatch or missing merge commit")
        if "installed" in row:
            installed = row["installed"]
            if not isinstance(installed, dict) or not all(
                text_present(installed.get(key)) for key in ("artifact", "version_or_sha", "proof")
            ):
                errors.append("installed requires artifact, version_or_sha and proof")
            else:
                proof = Path(installed["proof"])
                if not proof.is_absolute():
                    proof = Path(evidence_dir) / proof
                if proof.is_file():
                    return True, "verified installed artifact receipt"
                errors.append(f"installed proof file missing: {proof}")
        return False, "; ".join(errors) if errors else "no landing evidence"


def classify(row, verifier, evidence_dir):
    disp = final_disposition(row)
    kind = conversion_class(disp)
    # Confirmations are never converted into changes by an unrelated receipt.
    if kind == "confirm":
        return kind, None
    verified, reason = verifier.verify(row, evidence_dir)
    if verified:
        return "converged", None
    if "landed" in row or "installed" in row:
        return "open", reason
    if disp == "MERGED-PR":
        return "proposed", reason
    if kind == "dropped" and not text_present(row.get("reason")):
        return "open", "rejected disposition requires a reason"
    return kind, None


def read_jsonl(paths):
    rows = []
    for path in paths:
        with open(path) as fh:
            for number, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError as exc:
                    raise ValueError(f"{path}:{number}: invalid JSON") from exc
                if not isinstance(row, dict) or not text_present(row.get("id")):
                    raise ValueError(f"{path}:{number}: row requires a string id")
                rows.append(row)
    return rows


def fold_updates(rows):
    """Updates amend explicit bases, preserving base identity and input order."""
    bases, updates = {}, []
    for row in rows:
        if row.get("update"):
            updates.append(row)
        elif row["id"] in bases:
            raise ValueError(f"duplicate base row id: {row['id']}")
        else:
            bases[row["id"]] = dict(row)
    for update in updates:
        base_id = update.get("base_row_id")
        if base_id not in bases:
            raise ValueError(f"update {update['id']} has missing base: {base_id}")
        bases[base_id].update({key: value for key, value in update.items()
                              if key not in {"id", "base_row_id", "update"}})
    return list(bases.values()), len(updates)


def rescore(row_paths, landings_path, out_dir, offline=None):
    raw = read_jsonl(row_paths)
    rows, updates = fold_updates(raw)
    landings = {}
    row_ids = {row["id"] for row in rows}
    for entry in read_jsonl([landings_path]):
        if entry["id"] not in row_ids:
            raise ValueError(f"landing id has no base row: {entry['id']}")
        if entry["id"] in landings:
            raise ValueError(f"duplicate landing id: {entry['id']}")
        landings[entry["id"]] = entry
    verifier = LandingVerifier(landings.values(), offline)
    counts = dict.fromkeys(("landed", "rejected", "open"), 0)
    open_by_owner = collections.defaultdict(list)
    scored = []
    for row in rows:
        entry = landings.get(row["id"], {})
        disp = final_disposition(row)
        owner = entry.get("owner") or row.get("track") or "unassigned"
        if not isinstance(owner, str):
            raise ValueError(f"owner/track must be a string: {row['id']}")
        actionable = conversion_class(disp) != "confirm"
        evidence = {key: entry[key] for key in ("landed", "installed", "rejected") if key in entry}
        if not actionable:
            state, reason = "excluded", "KEEP confirmation"
        else:
            verified, reason = verifier.verify(entry, Path(landings_path).resolve().parent)
            rejection = entry.get("rejected")
            if verified:
                state = "landed"
            elif "landed" in entry or "installed" in entry:
                state = "open"
            elif "rejected" in entry:
                rejection_reason = rejection.get("reason") if isinstance(rejection, dict) else None
                if text_present(rejection_reason):
                    state, reason = "rejected", rejection_reason
                else:
                    state, reason = "open", "rejected requires a reason"
            elif conversion_class(disp) == "dropped":
                if text_present(row.get("reason")):
                    state, reason = "rejected", row["reason"]
                else:
                    state, reason = "open", "rejected disposition requires a reason"
            else:
                state = "open"
            counts[state] += 1
        result = {**row, "final_disposition": disp, "actionable": actionable,
                  "state": state, "owner": owner, "reason": reason,
                  "landing_evidence": evidence}
        scored.append(result)
        if state == "open":
            open_by_owner[owner].append(result)
    actionable = sum(counts.values())
    report = {"definition_changed": DEFINITION_CHANGED, "raw": len(raw),
              "updates_folded": updates, "total": len(rows), "actionable": actionable,
              "counts": counts, "open_by_owner": dict(open_by_owner), "rows": scored}
    out = Path(out_dir)
    # Refuse output paths that would overwrite any read-only input.
    inputs = {Path(p).resolve() for p in [*row_paths, landings_path, *([offline] if offline else [])]}
    outputs = [out / "CONVERGENCE.md", out / "convergence.json"]
    if any(p.resolve() in inputs for p in outputs):
        raise ValueError("output would overwrite a read-only input")
    out.mkdir(parents=True, exist_ok=True)
    (out / "convergence.json").write_text(json.dumps(report, indent=2) + "\n")
    lines = ["# Weave convergence", "",
             f"Definition changed on {DEFINITION_CHANGED}: only verified landings count.", "",
             f"Actionable: {actionable} | Landed: {counts['landed']} | Rejected: {counts['rejected']} | Open: {counts['open']}",
             f"Rows: {len(rows)} ({len(raw)} raw; {updates} updates folded).", "", "## Open by owner"]
    for owner in sorted(open_by_owner):
        lines.extend(["", f"### {owner} ({len(open_by_owner[owner])})"])
        lines.extend(f"- {r['id']} [{r['final_disposition']}]: {r['reason']}" for r in open_by_owner[owner])
    lines.extend(["", "## Every row", ""])
    lines.extend(f"- {r['id']}: {r['state']} | {r['owner']} | {r['final_disposition']} | {r['reason']}" for r in scored)
    (out / "CONVERGENCE.md").write_text("\n".join(lines) + "\n")
    print(f"CONVERGENCE: landed={counts['landed']} rejected={counts['rejected']} open={counts['open']} actionable={actionable}")
    print(f"ROWS: total={len(rows)} raw={len(raw)} updates_folded={updates}")
    return 0


def audit_dispositions(findings):
    """Enforce the routing contract: every finding has a known disposition, and
    every DROPPED finding states a reason. Returns a list of violations."""
    violations = []
    for r in findings:
        disp = final_disposition(r)
        if disp not in DISPOSITION_CLASS:
            violations.append(("unknown-disposition", r.get("id", "?"), disp))
        if conversion_class(disp) == "dropped":
            if not text_present(r.get("reason")):
                violations.append(("dropped-without-reason", r.get("id", "?"), disp))
    return violations


def build(find_dir, out_dir, title, tokens, strict, offline=None):
    rows, malformed, files, empty = load_findings(find_dir)
    findings = dedup(rows)

    by_track = collections.Counter(r["track"] for r in findings)
    by_type = collections.Counter(r["type"] for r in findings)
    by_disp = collections.Counter(final_disposition(r) for r in findings)
    verifier = LandingVerifier(findings, offline)
    classifications = [classify(r, verifier, Path(find_dir)) for r in findings]
    by_class = collections.Counter(kind for kind, _ in classifications)
    recurring = [r for r in findings if r.get("recurring")]
    high = sorted(
        [r for r in findings if r.get("importance", 0) >= 8],
        key=lambda r: -r.get("importance", 0),
    )

    converged = by_class.get("converged", 0)
    proposed = by_class.get("proposed", 0)
    open_ = by_class.get("open", 0)
    dropped = by_class.get("dropped", 0)
    confirm = by_class.get("confirm", 0)
    total = len(findings)
    actionable = converged + proposed + open_ + dropped  # confirmations excluded from this denominator
    # TWO denominators, both reported:
    #   strict  = converged / total deduped findings  (the spec §4 anti-waste metric —
    #             includes KEEP confirmations in the denominator; the harshest, headline number)
    #   actionable = converged / actionable           (refined — you can't "convert" a
    #             validated what-worked confirmation, so KEEP is excluded here)
    conversion_strict = (converged / total) if total else 0.0
    conversion_rate = (converged / actionable) if actionable else 0.0
    cost_per_converted = (tokens / converged) if (tokens and converged) else None

    violations = audit_dispositions(findings)
    for row, (_, reason) in zip(findings, classifications):
        if reason:
            violations.append(("landing-unverified", row.get("id", "?"), reason))

    metrics = {
        "raw": len(rows),
        "deduped": len(findings),
        "malformed": malformed,
        "files": files,
        "empty_sessions": empty,
        "by_track": dict(by_track),
        "by_type": dict(by_type),
        "by_disposition": dict(by_disp),
        "by_conversion_class": dict(by_class),
        "recurring_count": len(recurring),
        "high_importance_count": len(high),
        "converged": converged,
        "proposed": proposed,
        "definition_changed": DEFINITION_CHANGED,
        "open": open_,
        "dropped": dropped,
        "confirmations": confirm,
        "actionable": actionable,
        "conversion_to_change": round(conversion_strict, 4),            # spec §4: ÷ total (headline)
        "conversion_to_change_strict": round(conversion_strict, 4),     # converged ÷ total deduped
        "conversion_to_change_actionable": round(conversion_rate, 4),   # converged ÷ actionable (excl KEEP)
        "tokens": tokens,
        "tokens_per_converted_finding": (
            round(cost_per_converted) if cost_per_converted else None
        ),
        "disposition_violations": len(violations),
    }

    os.makedirs(out_dir, exist_ok=True)
    json.dump(
        {"findings": findings, "metrics": metrics, "violations": violations},
        open(os.path.join(out_dir, "ledger.json"), "w"),
        indent=2,
    )

    pct = f"{conversion_rate * 100:.0f}%"
    pct_strict = f"{conversion_strict * 100:.0f}%"
    L = []
    L.append(f"# {title}\n")
    L.append(
        f"> {len(findings)} deduped findings ({len(rows)} raw, {malformed} malformed "
        f"lines skipped) from {files} session findings-files ({empty} empty).\n"
    )
    L.append("## Conversion-to-change (the only metric that matters)\n")
    L.append(f"Definition changed on {DEFINITION_CHANGED}: proposals no longer count as converged.\n")
    L.append(f"- **Proposed (not yet landed):** {proposed} (PR-FILED / PR-FIX / SKILL-NEW / SKILL-EDIT, or MERGED-PR without evidence).\n")
    L.append(
        f"- **Conversion-to-change (spec §4, ÷ total): {pct_strict}** — {converged} of "
        f"{total} findings carry a verified merged PR or installed artifact receipt. "
        "A weave with 0% conversion is token-waste, full stop.\n"
    )
    L.append(
        f"- **Conversion-to-change (refined, ÷ actionable): {pct}** — {converged} of "
        f"{actionable} *actionable* findings (excludes {confirm} KEEP confirmations, which "
        "can't be 'converted').\n"
    )
    L.append(
        f"- **In flight (open):** {open_} (DEEP-RESEARCH / FOLLOW-UP) · "
        f"**Dropped (with reason):** {dropped} (REJECTED / PARKED / DUPLICATE) · "
        f"**Confirmations (what-worked, excluded):** {confirm} (KEEP)\n"
    )
    if cost_per_converted:
        L.append(
            f"- **Token cost per acted-on finding:** ~{round(cost_per_converted):,} "
            f"tokens ({tokens:,} weave tokens ÷ {converged} converged). "
            "This is the number that says whether the weave was worth it.\n"
        )
    if violations:
        L.append(
            f"- **⚠️ {len(violations)} disposition violations** — findings with an "
            "unknown disposition, missing rejection reason, or unverified landing. See ledger.json `violations`. "
            "Every finding MUST route to a tracked disposition; a drop MUST state why.\n"
        )
    if violations:
        L.append("\n## Disposition and landing violations\n")
        L.extend(f"- {fid}: {kind} — {detail}\n" for kind, fid, detail in violations)
    L.append("\n## Metrics\n")
    L.append("- **By track:** " + " · ".join(f"{k}:{v}" for k, v in by_track.most_common()) + "\n")
    L.append("- **By type:** " + " · ".join(f"{k}:{v}" for k, v in by_type.most_common()) + "\n")
    L.append("- **By disposition:** " + " · ".join(f"{k}:{v}" for k, v in by_disp.most_common()) + "\n")
    L.append(f"- **Recurring:** {len(recurring)} · **High-importance (>=8):** {len(high)}\n")

    L.append("\n## High-importance findings (>=8)\n")
    for r in high:
        L.append(
            f"- **[{r['track']}/{final_disposition(r)}] {r.get('title', '')}** "
            f"(imp {r.get('importance')}{', RECURRING' if r.get('recurring') else ''})  \n"
            f"  {r.get('detail', '')}  \n"
            f"  _evidence:_ {r.get('evidence', '')}  \n"
            f"  _src:_ {r['_src_file']}\n"
        )

    L.append("\n## All findings by track\n")
    for t in TRACKS:
        tr = [r for r in findings if r["track"] == t]
        if not tr:
            continue
        L.append(f"\n### {t} ({len(tr)})\n")
        for r in sorted(tr, key=lambda r: -r.get("importance", 0)):
            L.append(
                f"- [{final_disposition(r)}|imp{r.get('importance')}|{r.get('type')}] "
                f"**{r.get('title', '')}** — {r.get('detail', '')[:240]}  \n"
                f"  _ev:_ {r.get('evidence', '')[:200]}\n"
            )
    # any tracks not in the canonical list
    extra = sorted(set(by_track) - set(TRACKS))
    for t in extra:
        tr = [r for r in findings if r["track"] == t]
        L.append(f"\n### {t} ({len(tr)}) [non-canonical track]\n")
        for r in sorted(tr, key=lambda r: -r.get("importance", 0)):
            L.append(
                f"- [{final_disposition(r)}|imp{r.get('importance')}|{r.get('type')}] "
                f"**{r.get('title', '')}** — {r.get('detail', '')[:240]}\n"
            )

    open(os.path.join(out_dir, "ACTION-LEDGER.md"), "w").write("\n".join(L))

    print(f"DEFINITION: changed on {DEFINITION_CHANGED}; only verified landings converge")
    print(f"LEDGER: {len(findings)} deduped / {len(rows)} raw ({malformed} malformed) from {files} files ({empty} empty)")
    print(f"CONVERSION-TO-CHANGE: strict(÷total)={pct_strict}  refined(÷actionable)={pct}  "
          f"(converged={converged} proposed={proposed} open={open_} dropped={dropped} confirm={confirm} total={total} actionable={actionable})")
    if cost_per_converted:
        print(f"TOKENS-PER-CONVERTED: ~{round(cost_per_converted):,}")
    print(f"by_track: {dict(by_track)}")
    print(f"by_disposition: {dict(by_disp)}")
    if violations:
        print(f"⚠️  {len(violations)} disposition violations (see ledger.json)")
        for kind, fid, disp in violations[:10]:
            print(f"   - {kind}: {fid} (disposition={disp})")
    print(f"-> {os.path.join(out_dir, 'ACTION-LEDGER.md')} + ledger.json")

    if strict and violations:
        return 2
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    if len(sys.argv) > 1 and sys.argv[1] == "rescore":
        p.add_argument("--rows", nargs="+", action="extend", required=True, help="verified rows JSONL; repeatable")
        p.add_argument("--landings", required=True, help="landing/rejection evidence JSONL keyed by id")
        p.add_argument("--out", required=True, help="output directory (only write destination)")
        p.add_argument("--offline", help="JSON map: PR URL -> recorded gh state/mergeCommit answer")
        args = p.parse_args(sys.argv[2:])
        try:
            return rescore(args.rows, args.landings, args.out, args.offline)
        except (OSError, ValueError) as exc:
            p.error(str(exc))
    # Accept explicit 'build' while preserving the historical flag-only command.
    argv = sys.argv[2:] if sys.argv[1:2] == ["build"] else sys.argv[1:]
    p.add_argument("--offline", help="JSON map: PR URL -> recorded gh state/mergeCommit answer")
    p.add_argument("--findings-dir", required=True, help="dir of per-session findings *.jsonl")
    p.add_argument("--out-dir", default=None, help="where to write ledger.json + ACTION-LEDGER.md (default: --findings-dir's parent)")
    p.add_argument("--title", default="Weave Action-Ledger", help="ledger H1 title")
    p.add_argument("--tokens", type=int, default=0, help="total weave output tokens, for cost-per-converted")
    p.add_argument("--strict", action="store_true", help="exit 2 if any disposition violations (use in CI / smoke)")
    args = p.parse_args(argv)
    find_dir = args.findings_dir
    if not os.path.isdir(find_dir):
        print(f"ERROR: findings-dir not found: {find_dir}", file=sys.stderr)
        return 1
    out_dir = args.out_dir or os.path.dirname(os.path.abspath(find_dir.rstrip("/")))
    try:
        return build(find_dir, out_dir, args.title, args.tokens, args.strict, args.offline)
    except (OSError, ValueError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
