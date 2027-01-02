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
Skill text alone does not close a finding. When any label a row has carried (first,
  final, or replaced by an update) is SKILL-EDIT or SKILL-NEW, the receipt must also
  hold exactly one of (otherwise the row stays open, with the reason):
    "guard": {"kind": "test|ratchet|gate|lint", "artifact": "<merged PR URL or repo path, not .md>",
              "failed_before": true, "passes_after": true}
    "no_guard": {"reason": "<why no check is possible>", "date": "YYYY-MM-DD", "by": "<who>"}
  Live rescore holds any other label to this too when its merged PR changed only
  .md files. The aggregator and --offline cannot see a PR's files, and say so.
  Both commands fold updates by base id. The aggregator then deduplicates by track and title.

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
import datetime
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
SKILL_TEXT = {"SKILL-EDIT", "SKILL-NEW"}
GUARD_KINDS = {"test", "ratchet", "gate", "lint"}
FILES_NOT_CHECKED = ("PR files not checked: a row with another label may rest on a .md-only PR; "
                     "only a live rescore can tell")
KNOWN_DISPOSITIONS = sorted(DISPOSITION_CLASS)

# Tracks seed the gen-10 large-plan lanes; "cross-cutting" is the catch-all.
TRACKS = [
    "cmuxLayer", "BrainLayer", "VoiceLayer", "MCL", "MCP-layer",
    "WhatsApp-alert", "skill-creator", "dashboard", "plans", "collab",
    "cross-cutting",
]


def drop_derived(row):
    """Remove fields only this script may set, so an input row cannot state its own result."""
    for field in ("closed_by", "held_open", "files_scope", "prior_labels"):
        row.pop(field, None)
    if isinstance(row.get("applied_receipt"), dict):
        row["applied_receipt"].pop("files_scope", None)
    return row


def load_findings(find_dir: str, allowed=None, violations=None):
    rows, malformed, files, empty, excluded = [], 0, 0, 0, 0
    for fp in sorted(glob.glob(os.path.join(find_dir, "*.jsonl"))):
        if allowed is not None and os.path.basename(fp) not in allowed:
            with open(fp, errors="replace") as fh:
                excluded += sum(1 for line in fh if line.strip())
            continue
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
                if not isinstance(o, dict):
                    malformed += 1
                    continue
                # An update patches only the fields it supplies.
                if not o.get("update"):
                    o.setdefault("track", "cross-cutting")
                    if violations is not None and "disposition" not in o:
                        violations.append(("missing-disposition", o.get("id", "?"), None))
                    o.setdefault("disposition", "FOLLOW-UP")
                    o.setdefault("importance", 5)
                    o.setdefault("type", "unknown")
                    o.setdefault("recurring", False)
                if isinstance(o.get("disposition"), (list, dict)):
                    o["disposition"] = json.dumps(o["disposition"])  # reported as unknown
                o["_src_file"] = os.path.basename(fp)
                rows.append(drop_derived(o))
        if not had_content:
            empty += 1
    return rows, malformed, files, empty, excluded


def dedup(rows):
    """Dedup by track/title; prefer proved application, then highest importance.
    A skill-text winner that cannot close yields to a copy that can, if the whole title matches."""
    seen, closing = {}, {}

    for r in rows:
        key = (r.get("track"), r.get("title", "").strip().casefold())
        rank = (applied_receipt_key(r) is not None, r.get("importance", 0))
        if key not in seen or rank > (
                applied_receipt_key(seen[key]) is not None, seen[key].get("importance", 0)):
            seen[key] = r
        if is_skill_text(r) and can_convert(effective_disposition(r)) and settle(r)[0] and (
                key not in closing or r.get("importance", 0) > closing[key].get("importance", 0)):
            closing[key] = r
    return [closing.get(key, r) if is_skill_text(r) and not settle(r)[0] else r
            for key, r in seen.items()]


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


def labels_carried(row):
    """Every label the row has had: first, final, and those fold_updates saw replaced."""
    prior = row.get("prior_labels")
    labels = [*(prior if isinstance(prior, list) else []),
              row.get("disposition"), row.get("fable_final_disposition")]
    return list(dict.fromkeys(label for label in labels if isinstance(label, str)))


def is_skill_text(row):
    return not SKILL_TEXT.isdisjoint(labels_carried(row))


def guard_problem(receipt):
    """Return (closed_by, None) or (None, why this receipt leaves skill text unguarded)."""
    guard, reason = receipt.get("guard"), receipt.get("no_guard")
    if guard is None and reason is None:
        return None, "skill text only: applied_receipt has neither guard nor no_guard"
    if guard is not None and reason is not None:
        return None, "applied_receipt has both guard and no_guard; give one"

    def text(value):
        return isinstance(value, str) and bool(value.strip())

    if guard is not None:
        if not isinstance(guard, dict):
            return None, "guard must be an object"
        if not isinstance(guard.get("kind"), str) or guard["kind"] not in GUARD_KINDS:
            return None, "guard.kind must be one of " + ", ".join(sorted(GUARD_KINDS))
        artifact = guard.get("artifact")
        if not text(artifact) or not (
                re.fullmatch(r"https://[^/\s]+/[^/\s]+/[^/\s]+/pull/[0-9]+", artifact) if "://" in artifact
                else not artifact.startswith(("/", "~")) and ".." not in artifact.split("/")):
            return None, "guard.artifact must be a PR URL or a path inside the repo"
        if artifact.strip().lower().endswith(".md"):
            return None, "guard.artifact is a .md file, which cannot fail; name the check that runs"
        for field in ("failed_before", "passes_after"):
            if guard.get(field) is not True:
                return None, f"guard.{field} must be true"
        return "guard", None
    if not isinstance(reason, dict):
        return None, "no_guard must be an object"
    for field in ("reason", "by"):
        if not text(reason.get(field)):
            return None, f"no_guard.{field} must be non-empty"
    date = reason.get("date")
    try:
        if not isinstance(date, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date):
            raise ValueError
        datetime.date.fromisoformat(date)
    except ValueError:
        return None, "no_guard.date must be a real YYYY-MM-DD date"
    return "dated-reason", None


def settle(row):
    """Shared by build and rescore: (landed, closed_by, why it is held open).

    closed_by is set only for rows the skill-text rule covers; a row without an
    accepted receipt is open with no reason here, since the receipt is the gap.
    """
    if applied_receipt_key(row) is None:
        return False, None, None
    receipt = row["applied_receipt"]
    if not is_skill_text(row) and receipt.get("files_scope") != "text-only":
        return True, None, None
    closed_by, problem = guard_problem(receipt)
    if problem and not is_skill_text(row):
        problem = "PR changed only .md files; " + problem
    return closed_by is not None, closed_by, problem


def skill_text_groups(rows):
    """Rows the skill-text rule closed or held, for both reports and their metrics."""
    groups = dict(guard=[r for r in rows if r.get("closed_by") == "guard"],
                  reason=[r for r in rows if r.get("closed_by") == "dated-reason"],
                  held=[r for r in rows if r.get("held_open")])
    metrics = dict(closed_with_guard=len(groups["guard"]),
                   closed_with_dated_reason=len(groups["reason"]),
                   skill_text_held_open=len(groups["held"]))
    return groups, metrics


def skill_text_lines(groups):
    def flat(value):
        return " ".join(str(value).split())

    lines = ["## Skill-text findings", "", f"### Closed with a guard ({len(groups['guard'])})", ""]
    for r in groups["guard"]:
        guard = r["applied_receipt"]["guard"]
        lines.append(f"- {r.get('id', '?')}: {guard['kind']} | {flat(guard['artifact'])}")
    lines += ["", f"### Closed with a dated reason, no check ({len(groups['reason'])})", ""]
    for r in groups["reason"]:
        why = r["applied_receipt"]["no_guard"]
        lines.append(f"- {r.get('id', '?')}: {flat(why['reason'])} ({why['date']}, {flat(why['by'])})")
    lines += ["", f"### Applied but held open ({len(groups['held'])})", ""]
    lines += [f"- {r.get('id', '?')}: {r['held_open']}" for r in groups["held"]]
    return lines + [""]


def effective_disposition(row):
    return row.get("fable_final_disposition") or row.get("disposition")


def can_convert(disp):
    return isinstance(disp, str) and DISPOSITION_CLASS.get(disp) in ("converged", "open")


def classify_findings(findings):
    """Keep proposed dispositions intact; count each certified finding once."""
    classes = collections.Counter()
    for row in findings:
        disp = effective_disposition(row)
        cls = conversion_class(disp) if isinstance(disp, str) else "open"
        if can_convert(disp):
            landed, closed_by, held = settle(row)
            cls = "converged" if landed else "open"
            row.update(closed_by=closed_by, held_open=held)
        row["conversion_class"] = cls
        classes[cls] += 1
    return classes


def audit_dispositions(findings):
    """Enforce the routing contract: every finding has a known disposition, and
    every DROPPED finding states a reason. Returns a list of violations."""
    violations = []
    for r in findings:
        labels = [r.get("disposition")]
        if effective_disposition(r) != labels[0]:
            labels.append(effective_disposition(r))
        for disp in labels:
            if not isinstance(disp, str) or disp not in DISPOSITION_CLASS:
                violations.append(("unknown-disposition", r.get("id", "?"), disp))
            elif conversion_class(disp) == "dropped":
                reason = (r.get("reason") or r.get("detail") or "").strip()
                if not reason:
                    violations.append(("dropped-without-reason", r.get("id", "?"), disp))
    return violations


def build(find_dir, out_dir, title, tokens, strict, allowed=None):
    violations = []
    rows, malformed, files, empty, excluded = load_findings(find_dir, allowed, violations if strict else None)
    # Legacy findings without updates can share ids and still deduplicate by title.
    bases = rows
    if any(r.get("update") for r in rows):
        if any(not isinstance(r.get("id"), str) or not r["id"] for r in rows):
            raise ValueError("ledgers with updates require an id on every row")
        bases, _ = fold_updates(rows)
    findings = dedup(bases)

    by_track = collections.Counter(r["track"] for r in findings)
    by_type = collections.Counter(r["type"] for r in findings)
    by_disp = collections.Counter(r["disposition"] for r in findings)
    by_class = classify_findings(findings)
    receipt_counts = collections.Counter(
        applied_receipt_key(r) for r in findings if r["conversion_class"] == "converged"
    )
    reused_receipts = sum(count > 1 for count in receipt_counts.values())
    groups, guard_metrics = skill_text_groups(findings)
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

    violations.extend(audit_dispositions(findings))

    metrics = {
        "raw": len(rows),
        "deduped": len(findings),
        "malformed": malformed,
        "outside_corpus": excluded,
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
        **guard_metrics,
        "pr_files_checked": False,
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
    if excluded:
        L.append(f"> Left out rows from sessions outside the present corpus: {excluded}.\n")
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
            "unknown or missing disposition or DROPPED without a reason. See ledger.json `violations`. "
            "Every finding MUST route to a tracked disposition; a drop MUST state why.\n"
        )
    L += skill_text_lines(groups)
    L.append(f"_{FILES_NOT_CHECKED}._\n")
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
    print(f"SKILL TEXT: {guard_metrics}")
    print(f"NOTE: {FILES_NOT_CHECKED}")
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
                    rows.append(drop_derived(item))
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
        prior = labels_carried(bases[base])
        bases[base].update({k: v for k, v in update.items()
                            if k not in {"id", "update", "base_row_id"}}, prior_labels=prior)
    return list(bases.values()), len(updates)


def read_pr(url):
    try:
        result = subprocess.run(["gh", "pr", "view", url, "--json", "state,mergeCommit,baseRefName,files,changedFiles"],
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


def files_scope(answer):
    """text-only, other or unknown. gh lists at most 100 files; changedFiles is the full count."""
    files, total = answer.get("files"), answer.get("changedFiles")
    if not isinstance(files, list) or not files or not all(
            isinstance(f, dict) and isinstance(f.get("path"), str) for f in files):
        return "unknown"
    if not all(f["path"].lower().endswith(".md") for f in files):
        return "other"
    return "text-only" if total == len(files) else "unknown"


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
        checked.update(state="merged", files_scope=files_scope(answer))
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
    violations, unknown_files = [], []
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
        disp = effective_disposition(row)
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
            scored = dict(row, applied_receipt=checked)
            landed, closed_by, held = settle(scored)
            state, reason = "landed" if landed else "open", held or reason
            item.update(closed_by=closed_by, held_open=held)
            if landed:
                receipts[applied_receipt_key(scored)] += 1
                if not closed_by and not offline and checked.get("files_scope") != "other":
                    unknown_files.append(row["id"])
        item.update(state=state, reason=reason)
        results.append(item)
        if state != "excluded":
            counts[state] += 1
        if state == "open":
            owners[owner].append(item)
    groups, metrics = skill_text_groups(results)
    metrics.update(pr_files_checked=not offline, landed_with_unknown_files=None if offline else len(unknown_files))
    files_note = FILES_NOT_CHECKED if offline else (
        "Landed, but whether only .md files changed is unknown: " + (", ".join(unknown_files) or "none"))
    report = dict(counts=counts, metrics=metrics, files_note=files_note, actionable=sum(counts.values()), raw=len(raw), total=len(rows),
                  updates_folded=folded, receipts_covering_multiple_findings=sum(n > 1 for n in receipts.values()),
                  open_by_owner=dict(owners), rows=results, violations=violations)
    out.mkdir(parents=True, exist_ok=True)
    (out / "convergence.json").write_text(json.dumps(report, indent=2) + "\n")
    lines = ["# Weave convergence", "", f"Actionable: {report['actionable']} | " + " | ".join(f"{k}: {v}" for k, v in counts.items()),
             f"Rows: {len(rows)}; updates folded: {folded}", "", "## Open by owner"]
    for owner in sorted(owners):
        lines += ["", f"### {owner}"] + [f"- {r['id']}: {r['reason']}" for r in owners[owner]]
    lines += ["", *skill_text_lines(groups), files_note, "", "## Every row", ""] + [f"- {r['id']}: {r['state']} | {r['owner']} | {r['reason']}" for r in results]
    (out / "CONVERGENCE.md").write_text("\n".join(lines) + "\n")
    print(f"CONVERGENCE: {counts}; actionable={report['actionable']}; updates_folded={folded}")
    print(f"SKILL TEXT: {metrics}")
    print(f"NOTE: {files_note}")
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    if sys.argv[1:2] == ["rescore"]:
        p.add_argument("--rows", nargs="+", action="extend", required=True)
        p.add_argument("--landings", required=True)
        p.add_argument("--out", required=True)
        p.add_argument("--offline", action="store_true", help="trust recorded applied_receipt fields; no live checks, so a .md-only PR under another label is not caught")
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
    try:
        return build(find_dir, out_dir, args.title, args.tokens, args.strict)
    except ValueError as exc:
        p.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
