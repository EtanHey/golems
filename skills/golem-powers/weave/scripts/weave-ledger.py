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
Convergence also requires `applied_receipt`: {"kind": "merged-pr",
  "state": "merged", "artifact": "<PR URL>", "proof": "<proof path or URL>",
  "verified": true, "check": {"executed": true, "result": "passed"}}.
  Installed artifacts use kind "installed-artifact", state "installed", and an
  artifact identifying the installed version. These are caller-verified receipts;
  this offline aggregator validates their fields, not remote PR or machine state.
  Missing, skipped or failed checks leave the finding open. A verified receipt
  certifies every deduped finding citing it; receipt reuse is reported separately.
  FOLLOW-UP or DEEP-RESEARCH rows convert when their follow-up landed, not when proposed.

Usage:
  python3 weave-ledger.py --findings-dir DIR [--out-dir DIR]
                          [--title "Weave Action-Ledger — DATE"]
                          [--tokens N] [--strict]
  python3 weave-ledger.py rescore --rows ROWS.jsonl [LATE.jsonl ...]
                          --landings LANDINGS.jsonl --out DIR [--offline]

Rescore folds updates and reports landed / rejected / open with owners. Live
checks validate applied receipts; --offline trusts their recorded fields.
"""
from __future__ import annotations

import argparse
import collections
import glob
import json
import os
import sys
import re
import subprocess
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

# Canonical proposed disposition vocabulary. Conversion candidates additionally
# need a verified applied receipt; the disposition alone never proves a change.
#   converged  = candidate for conversion, subject to the receipt check below
#   open       = dispatched/filed but not yet landed (in flight)
#   dropped    = consciously not pursued — REASON REQUIRED in `detail`/`reason`
#   confirm    = validated good behavior ("what-worked") — not a change, excluded
#                from the conversion denominator (you can't "convert" a confirmation)
DISPOSITION_CLASS = {
    "MERGED-PR": "converged",
    "PR-FILED": "converged",
    "PR-FIX": "converged",
    "SKILL-NEW": "converged",
    "SKILL-EDIT": "converged",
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
    """Dedup by track/title; prefer proved application, then highest importance."""
    seen = {}
    for r in rows:
        key = (r.get("track"), (r.get("title", "")[:50]).lower().strip())
        rank = (applied_receipt_key(r) is not None, r.get("importance", 0))
        if key not in seen or rank > (
                applied_receipt_key(seen[key]) is not None, seen[key].get("importance", 0)):
            seen[key] = r
    return list(seen.values())


def conversion_class(disp: str) -> str:
    return DISPOSITION_CLASS.get(disp, "open")


def applied_receipt_key(row):
    """Return a verified applied artifact's identity, or None (fail closed)."""
    receipt = row.get("applied_receipt")
    if not isinstance(receipt, dict) or receipt.get("verified") is not True:
        return None
    kind = receipt.get("kind")
    states = {"merged-pr": "merged", "installed-artifact": "installed"}
    if not isinstance(kind, str) or kind not in states or receipt.get("state") != states[kind]:
        return None
    for field in ("artifact", "proof"):
        if not isinstance(receipt.get(field), str) or not receipt[field].strip():
            return None
    check = receipt.get("check")
    if (not isinstance(check, dict) or check.get("executed") is not True
            or check.get("result") != "passed"):
        return None
    return kind, receipt["artifact"].strip()


def classify_findings(findings):
    """Keep proposed dispositions intact; count each certified finding once."""
    classes = collections.Counter()
    for row in findings:
        cls = conversion_class(row["disposition"])
        if cls in ("converged", "open") and row["disposition"] in DISPOSITION_CLASS:
            receipt = applied_receipt_key(row)
            if receipt is None:
                cls = "open"
            else:
                cls = "converged"
        row["conversion_class"] = cls
        classes[cls] += 1
    return classes


def audit_dispositions(findings):
    """Enforce the routing contract: every finding has a known disposition, and
    every DROPPED finding states a reason. Returns a list of violations."""
    violations = []
    for r in findings:
        disp = r.get("disposition")
        if disp not in DISPOSITION_CLASS:
            violations.append(("unknown-disposition", r.get("id", "?"), disp))
        if conversion_class(disp) == "dropped":
            reason = (r.get("reason") or r.get("detail") or "").strip()
            if not reason:
                violations.append(("dropped-without-reason", r.get("id", "?"), disp))
    return violations


def build(find_dir, out_dir, title, tokens, strict):
    rows, malformed, files, empty = load_findings(find_dir)
    findings = dedup(rows)

    by_track = collections.Counter(r["track"] for r in findings)
    by_type = collections.Counter(r["type"] for r in findings)
    by_disp = collections.Counter(r["disposition"] for r in findings)
    by_class = classify_findings(findings)
    receipt_counts = collections.Counter(
        applied_receipt_key(r) for r in findings if r["conversion_class"] == "converged"
    )
    reused_receipts = sum(count > 1 for count in receipt_counts.values())
    recurring = [r for r in findings if r.get("recurring")]
    high = sorted(
        [r for r in findings if r.get("importance", 0) >= 8],
        key=lambda r: -r.get("importance", 0),
    )

    converged = by_class.get("converged", 0)
    open_ = by_class.get("open", 0)
    dropped = by_class.get("dropped", 0)
    confirm = by_class.get("confirm", 0)
    total = len(findings)
    actionable = converged + open_ + dropped  # confirmations excluded from this denominator
    # TWO denominators, both reported:
    #   strict  = converged / total deduped findings  (the spec §4 anti-waste metric —
    #             includes KEEP confirmations in the denominator; the harshest, headline number)
    #   actionable = converged / actionable           (refined — you can't "convert" a
    #             validated what-worked confirmation, so KEEP is excluded here)
    conversion_strict = (converged / total) if total else 0.0
    conversion_rate = (converged / actionable) if actionable else 0.0
    cost_per_converted = (tokens / converged) if (tokens and converged) else None

    violations = audit_dispositions(findings)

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
        "receipts_covering_multiple_findings": reused_receipts,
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
    L.append(
        f"- **Conversion-to-change (spec §4, ÷ total): {pct_strict}** — {converged} of "
        f"{total} findings have verified applied receipts (merged PR or installed artifact, "
        "with proof and an executed passing check). "
        "A weave with 0% conversion is token-waste, full stop.\n"
    )
    L.append(
        f"- **Conversion-to-change (refined, ÷ actionable): {pct}** — {converged} of "
        f"{actionable} *actionable* findings (excludes {confirm} KEEP confirmations, which "
        "can't be 'converted').\n"
    )
    L.append(
        f"- **In flight (open):** {open_} (proposed or awaiting verified application) · "
        f"**Dropped:** {dropped} (REJECTED / PARKED / DUPLICATE, with reason) · "
        f"**Confirmations (what-worked, excluded):** {confirm} (KEEP)\n"
    )
    L.append(f"- **Receipts covering more than one finding:** {reused_receipts}\n")
    if cost_per_converted:
        L.append(
            f"- **Token cost per acted-on finding:** ~{round(cost_per_converted):,} "
            f"tokens ({tokens:,} weave tokens ÷ {converged} converged). "
            "This is the number that says whether the weave was worth it.\n"
        )
    if violations:
        L.append(
            f"- **⚠️ {len(violations)} disposition violations** — findings with an "
            "unknown disposition or DROPPED without a reason. See ledger.json `violations`. "
            "Every finding MUST route to a tracked disposition; a drop MUST state why.\n"
        )
    L.append("\n## Metrics\n")
    L.append("- **By track:** " + " · ".join(f"{k}:{v}" for k, v in by_track.most_common()) + "\n")
    L.append("- **By type:** " + " · ".join(f"{k}:{v}" for k, v in by_type.most_common()) + "\n")
    L.append("- **By disposition:** " + " · ".join(f"{k}:{v}" for k, v in by_disp.most_common()) + "\n")
    L.append(f"- **Recurring:** {len(recurring)} · **High-importance (>=8):** {len(high)}\n")

    L.append("\n## High-importance findings (>=8)\n")
    for r in high:
        L.append(
            f"- **[{r['track']}/{r['disposition']}] {r.get('title', '')}** "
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
                f"- [{r['disposition']}|imp{r.get('importance')}|{r.get('type')}] "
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
                f"- [{r['disposition']}|imp{r.get('importance')}|{r.get('type')}] "
                f"**{r.get('title', '')}** — {r.get('detail', '')[:240]}\n"
            )

    open(os.path.join(out_dir, "ACTION-LEDGER.md"), "w").write("\n".join(L))

    print(f"LEDGER: {len(findings)} deduped / {len(rows)} raw ({malformed} malformed) from {files} files ({empty} empty)")
    print(f"CONVERSION-TO-CHANGE: strict(÷total)={pct_strict}  refined(÷actionable)={pct}  "
          f"(converged={converged} open={open_} dropped={dropped} confirm={confirm} total={total} actionable={actionable})")
    print(f"RECEIPTS COVERING MORE THAN ONE FINDING: {reused_receipts}")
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


def read_rows(paths, source_dirs=None):
    rows = []
    for path in paths:
        with open(path) as source:
            for number, line in enumerate(source, 1):
                if line.strip():
                    item = json.loads(line)
                    if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
                        raise ValueError(f"{path}:{number}: row needs an id")
                    rows.append(item)
                    if source_dirs is not None:
                        source_dirs[item["id"]] = Path(path).resolve().parent
    return rows


def fold_updates(rows):
    bases, updates = {}, []
    for row in rows:
        if row.get("update"):
            updates.append(row)
        elif row["id"] in bases:
            raise ValueError(f"duplicate base id: {row['id']}")
        else:
            bases[row["id"]] = dict(row)
    for update in updates:
        base = update.get("base_row_id")
        if base not in bases:
            raise ValueError(f"update {update['id']} has missing base: {base}")
        bases[base].update({k: v for k, v in update.items()
                            if k not in {"id", "update", "base_row_id"}})
    return list(bases.values()), len(updates)


def read_pr(url):
    try:
        result = subprocess.run(["gh", "pr", "view", url, "--json", "state,mergeCommit,baseRefName"],
                                capture_output=True, text=True, timeout=30)
        answer = json.loads(result.stdout) if result.returncode == 0 else {}
        if not isinstance(answer, dict):
            return {}
        repo = url.rsplit("/pull/", 1)[0]
        default = subprocess.run(["gh", "repo", "view", repo, "--json", "defaultBranchRef"],
                                 capture_output=True, text=True, timeout=30)
        info = json.loads(default.stdout) if default.returncode == 0 else {}
        ref = info.get("defaultBranchRef") if isinstance(info, dict) else None
        answer["default_branch"] = ref.get("name") if isinstance(ref, dict) else None
        return answer
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


def verify_application(receipt, directory, offline, answers):
    """Return a copied canonical receipt and reason; never mutate input rows."""
    if not isinstance(receipt, dict):
        return receipt, "no applied_receipt"
    checked = dict(receipt)
    if offline:
        reason = "recorded passing receipt" if applied_receipt_key({"applied_receipt": checked}) else "applied_receipt is unverified or incomplete"
        return checked, reason
    checked.update(verified=False, check={"executed": False, "result": "skipped"})
    if not all(isinstance(checked.get(k), str) and checked[k].strip() for k in ("kind", "artifact", "proof")):
        return checked, "applied_receipt requires kind, artifact and proof"
    checked["check"] = {"executed": True, "result": "failed"}
    if checked["kind"] == "installed-artifact":
        if applied_receipt_key({"applied_receipt": receipt}) is None:
            return checked, "recorded installed receipt is unverified or incomplete"
        directory = directory.resolve()
        proof = Path(checked["proof"])
        if not proof.is_absolute():
            proof = directory / proof
        try:
            proof = proof.resolve()
            if not proof.is_relative_to(directory):
                return checked, "installed proof must stay inside the findings directory"
            if not proof.is_file():
                return checked, "installed proof file missing"
        except (OSError, RuntimeError):
            return checked, "installed proof path is inaccessible"
        checked["state"] = "installed"
    elif checked["kind"] == "merged-pr":
        # A commit URL pins both the expected repository and full merge SHA.
        pr = re.fullmatch(r"https://([^/]+)/([^/]+/[^/]+)/pull/[0-9]+", checked["artifact"])
        proof = re.fullmatch(r"https://([^/]+)/([^/]+/[^/]+)/commit/([0-9a-f]{40})", checked["proof"])
        if not pr or not proof or pr.groups() != proof.groups()[:2]:
            return checked, "merged-pr proof must pin a commit URL in the PR repository"
        url = checked["artifact"]
        if url not in answers:
            answers[url] = read_pr(url)
        answer = answers[url]
        if not isinstance(answer, dict) or answer.get("state") != "MERGED":
            return checked, "PR is not confirmed MERGED"
        expected_base = checked.get("base", answer.get("default_branch"))
        if not isinstance(expected_base, str) or not expected_base or answer.get("baseRefName") != expected_base:
            return checked, "PR base does not match the receipt base or repository default branch"
        merge = answer.get("mergeCommit")
        if not isinstance(merge, dict) or merge.get("oid") != proof[3]:
            return checked, "PR merge SHA mismatch"
        checked["state"] = "merged"
    else:
        return checked, "unknown applied_receipt kind"
    checked.update(verified=True, check={"executed": True, "result": "passed"})
    return checked, "verified applied receipt"


def rescore(paths, landings_path, output, offline=False):
    source_dirs = {}
    raw = read_rows(paths, source_dirs)
    rows, folded = fold_updates(raw)
    evidence, ids = {}, {r["id"] for r in rows}
    for entry in read_rows([landings_path]):
        if entry["id"] not in ids or entry["id"] in evidence:
            raise ValueError(f"unknown or duplicate landing id: {entry['id']}")
        evidence[entry["id"]] = entry
    inputs = {Path(p).resolve() for p in [*paths, landings_path]}
    out = Path(output)
    if any((out / name).resolve() in inputs for name in ("convergence.json", "CONVERGENCE.md")):
        raise ValueError("output would overwrite a read-only input")
    violations = []
    counts = dict.fromkeys(("landed", "rejected", "open"), 0)
    owners, results, answers, receipts = collections.defaultdict(list), [], {}, collections.Counter()
    if not offline:
        candidates = [evidence.get(r["id"], {}).get("applied_receipt", r.get("applied_receipt")) for r in rows]
        urls = sorted({r["artifact"] for r in candidates if isinstance(r, dict)
                       and r.get("kind") == "merged-pr" and isinstance(r.get("artifact"), str)
                       and re.fullmatch(r"https://[^/]+/[^/]+/[^/]+/pull/[0-9]+", r["artifact"])})
        with ThreadPoolExecutor(max_workers=4) as pool:
            answers.update(zip(urls, pool.map(read_pr, urls)))
    for row in rows:
        entry = evidence.get(row["id"], {})
        disp = row.get("fable_final_disposition") or row.get("disposition")
        owner = entry.get("owner") or row.get("track") or "unassigned"
        if not isinstance(owner, str):
            raise ValueError(f"owner/track must be a string: {row['id']}")
        item = dict(row, final_disposition=disp, owner=owner, actionable=disp != "KEEP")
        rejection = entry.get("rejected")
        reason = (rejection.get("reason") if isinstance(rejection, dict) else rejection) if "rejected" in entry else (row.get("reason") or row.get("detail"))
        if not isinstance(disp, str) or disp not in DISPOSITION_CLASS:
            state, reason = "open", "unknown or non-string disposition"
            violations.append(dict(id=row["id"], kind="invalid-disposition", value=disp))
        elif disp == "KEEP":
            state, reason = "excluded", "KEEP confirmation"
        elif "rejected" in entry or conversion_class(disp) == "dropped":
            state = "rejected" if isinstance(reason, str) and reason.strip() else "open"
            reason = reason if state == "rejected" else "rejection requires a reason string or {reason} object"
        else:
            applied = entry.get("applied_receipt", row.get("applied_receipt"))
            checked, reason = verify_application(applied, source_dirs[row["id"]], offline, answers)
            if applied is not None:
                item["applied_receipt"] = checked
            key = applied_receipt_key({"applied_receipt": checked})
            state = "landed" if key else "open"
            if key:
                receipts[key] += 1
        item.update(state=state, reason=reason)
        results.append(item)
        if state != "excluded":
            counts[state] += 1
        if state == "open":
            owners[owner].append(item)
    report = dict(counts=counts, actionable=sum(counts.values()), raw=len(raw), total=len(rows),
                  updates_folded=folded, receipts_covering_multiple_findings=sum(n > 1 for n in receipts.values()),
                  open_by_owner=dict(owners), rows=results, violations=violations)
    out.mkdir(parents=True, exist_ok=True)
    (out / "convergence.json").write_text(json.dumps(report, indent=2) + "\n")
    lines = ["# Weave convergence", "", f"Actionable: {report['actionable']} | " + " | ".join(f"{k}: {v}" for k, v in counts.items()),
             f"Rows: {len(rows)}; updates folded: {folded}", "", "## Open by owner"]
    for owner in sorted(owners):
        lines += ["", f"### {owner}"] + [f"- {r['id']}: {r['reason']}" for r in owners[owner]]
    lines += ["", "## Every row", ""] + [f"- {r['id']}: {r['state']} | {r['owner']} | {r['reason']}" for r in results]
    (out / "CONVERGENCE.md").write_text("\n".join(lines) + "\n")
    print(f"CONVERGENCE: {counts}; actionable={report['actionable']}; updates_folded={folded}")
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    if sys.argv[1:2] == ["rescore"]:
        p.add_argument("--rows", nargs="+", action="extend", required=True)
        p.add_argument("--landings", required=True)
        p.add_argument("--out", required=True)
        p.add_argument("--offline", action="store_true", help="trust recorded applied_receipt fields; no live checks")
        args = p.parse_args(sys.argv[2:])
        try:
            return rescore(args.rows, args.landings, args.out, args.offline)
        except (OSError, ValueError) as exc:
            p.error(str(exc))
    p.add_argument("--findings-dir", required=True, help="dir of per-session findings *.jsonl")
    p.add_argument("--out-dir", default=None, help="where to write ledger.json + ACTION-LEDGER.md (default: --findings-dir's parent)")
    p.add_argument("--title", default="Weave Action-Ledger", help="ledger H1 title")
    p.add_argument("--tokens", type=int, default=0, help="total weave output tokens, for cost-per-converted")
    p.add_argument("--strict", action="store_true", help="exit 2 if any disposition violations (use in CI / smoke)")
    args = p.parse_args()
    find_dir = args.findings_dir
    if not os.path.isdir(find_dir):
        print(f"ERROR: findings-dir not found: {find_dir}", file=sys.stderr)
        return 1
    out_dir = args.out_dir or os.path.dirname(os.path.abspath(find_dir.rstrip("/")))
    return build(find_dir, out_dir, args.title, args.tokens, args.strict)


if __name__ == "__main__":
    raise SystemExit(main())
