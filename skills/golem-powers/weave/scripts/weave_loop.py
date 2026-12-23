#!/usr/bin/env python3
"""Deterministic weave frontier: init, next, ingest, questions, status, round --workdir DIR.

`round` writes nothing (no folder, no lock) and prints one compact JSON line: status,
the current round's items with their manifest context and file paths, and the items whose
miner files (findings, answers, denominator, children) are not all complete on disk.
It serves a workflow helper agent; see weave_workflow.js.

Single orchestrator owns the run. Workers write only their round item's `out`.
No agents or network calls are made here. Empty findings files are valid receipts.
"""
import argparse
import fcntl
import hashlib
import json
import re
import random
import sys
import uuid
from collections import Counter
from pathlib import Path

KINDS = {"mine", "redteam", "regather", "verify", "widen"}


def norm(text):
    return " ".join(text.casefold().split())


def key_for(kind, target, claim):
    return hashlib.sha256(json.dumps([kind, target, norm(claim)]).encode()).hexdigest()


def text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected nonempty text")
    return value.strip()


def array(row, field):
    if not isinstance(row, dict) or not isinstance(row.get(field, []), list):
        raise ValueError(f"{field} requires a list on a finding object")
    return row.get(field, [])


def enqueue(state, kind, target, why, parent):
    if kind not in KINDS:
        raise ValueError(f"unknown kind: {kind}")
    target, why = text(target), text(why)
    key = key_for(kind, target, why)
    if key not in state["scheduled"]:
        state["scheduled"][key] = dict(key=key, kind=kind, target=target,
                                       parent_key=parent, round=None, why=why)
        state["pending"].append(key)
        state["yields"][parent] = state["yields"].get(parent, 0) + 1
    return key


def reader_entry(workdir, session):
    """A reader's manifest entry for one corpus session: label, source, range_manifest or src,
    centerpiece, ctx and out. `weave-run.py batches` builds its batch plan with it, and init
    uses it for corpus-only sessions, so a confirmation reader gets the same exact paths."""
    workdir, label = Path(workdir), text(session["label"])
    stem = label.replace("/", "__")
    entry = {"label": label}
    if "source" in session:
        entry["source"] = session["source"]
    if "ranges" in session:
        entry["range_manifest"] = str(workdir / "corpus-manifest.json")
    elif "src" in session:
        entry["src"] = session["src"]
    entry["centerpiece"] = session.get("centerpiece", False)
    entry["ctx"] = str(workdir / "mine-context" / f"{stem}.md")
    entry["out"] = str(workdir / "findings" / f"{stem}.jsonl")
    return entry


def init(args):
    plan = json.loads((args.workdir / "batch-manifest.json").read_text())
    sessions = [s for b in plan["batches"] for s in b["sessions"]]
    state = dict(status="RUNNING", run_id=uuid.uuid4().hex, rounds=[], scheduled={}, pending=[], yields={},
                 dry_streak=0, questions={}, bank_growth=0, unverified={}, mined=[],
                 sessions={}, finding_counts={}, confirmation_top_n=args.confirmation_top_n,
                 confirmation_spot_checks=args.confirmation_spot_checks,
                 max_items=args.max_items_per_round, max_rounds=args.max_rounds)
    corpus = args.workdir / "corpus-manifest.json"
    if corpus.exists():
        raw = json.loads(corpus.read_text())
        for session in raw if isinstance(raw, list) else raw["sessions"]:
            state["sessions"][text(session["label"])] = reader_entry(args.workdir, session)
    for session in sorted(sessions, key=lambda s: not s.get("centerpiece", False)):
        label = text(session["label"])
        state["sessions"][label] = session
        enqueue(state, "mine", label, "Initial batch plan", "root")
    if not state["pending"]:
        raise ValueError("empty batch plan: coverage defect")
    return state


def confirm(state):
    why = "confirmation sweep"
    candidates = [item for item in state["scheduled"].values()
                  if item["round"] is not None and item["why"] != why
                  and key_for("redteam", item["key"], why) not in state["scheduled"]]
    candidates.sort(key=lambda item: -state["yields"].get(item["key"], 0))
    for item in candidates[:state.get("confirmation_top_n", 5)]:
        enqueue(state, "redteam", item["key"], why, item["key"])
    labels = sorted(state["sessions"], key=lambda label: label in state["mined"])
    labels = [label for label in labels
              if (label not in state["mined"] or state["finding_counts"].get(label, 0) == 0)
              and key_for("widen", label, why) not in state["scheduled"]]
    for label in labels[:state.get("confirmation_spot_checks", 3)]:
        parent = key_for("mine", label, "Initial batch plan")
        enqueue(state, "widen", label, why, parent if parent in state["scheduled"] else "root")


def restore_counts(state):
    # Older state files lack counts: reconstruct them from actual receipts.
    if "finding_counts" not in state:
        state["finding_counts"] = {}
        for prior in state["rounds"]:
            if not prior["ingested"]:
                continue
            for item in prior["items"]:
                count = sum(bool(line.strip()) for line in Path(item["out"]).read_text().splitlines())
                target = item["target"]
                state["finding_counts"][target] = state["finding_counts"].get(target, 0) + count


def next_round(state, args):
    if state["rounds"] and not state["rounds"][-1]["ingested"]:
        raise ValueError("ingest the current round before next")
    if any(not q["processed"] for q in state["questions"].values()):
        raise ValueError("run questions --bank before next")
    # Retry unresolved verification, retaining its stable identity, never a dry leaf.
    for key in state["unverified"]:
        if key not in state["pending"]:
            state["pending"].append(key)
    if not state["pending"]:
        restore_counts(state)
        confirm(state)
        if not state["pending"]:
            # Recheck real confirmation work when every candidate has already been
            # visited; exhaustion alone cannot substitute for the second dry round.
            prior = [i["key"] for r in reversed(state["rounds"]) for i in r["items"]
                     if i["why"] == "confirmation sweep"]
            state["pending"] = list(dict.fromkeys(prior))[:min(state.get("confirmation_top_n", 5),
                state.get("max_items") or state.get("confirmation_top_n", 5))]
            if not state["pending"]:
                raise ValueError("no real confirmation work available")
    if state["max_rounds"] and len(state["rounds"]) >= state["max_rounds"] and state["pending"]:
        state["status"] = "BACKSTOP_HIT"
        return
    number = len(state["rounds"]) + 1
    pending = sorted(state["pending"], key=lambda k: -state["yields"].get(
        state["scheduled"][k]["parent_key"], 0))
    count = state["max_items"] or len(pending)
    selected, state["pending"] = pending[:count], pending[count:]
    items = []
    for key in selected:
        item = state["scheduled"][key]
        if item["round"] is None:
            item["round"] = number
        out = args.workdir / "loop" / f"round-{number}" / f"{key}.jsonl"
        out.parent.mkdir(parents=True, exist_ok=True)
        items.append(dict(item, round=number, out=str(out)))
    state["rounds"].append(dict(number=number, items=items,
                                carried=list(state["pending"]), ingested=False))


def finding_keys(state, item, finding):
    """Prefer normalized source-scoped claims; use ids only for claimless rows."""
    keys = []
    claim = next((finding[k] for k in ("claim", "title")
                  if isinstance(finding.get(k), str) and finding[k].strip()), None)
    if isinstance(claim, str) and claim.strip():
        target = item["target"]
        visited = set()
        while target in state["scheduled"] and target not in visited:
            visited.add(target)
            target = state["scheduled"][target]["target"]
        source = finding.get("source_path", target)
        keys.append(key_for("finding", source, claim))
    elif isinstance(finding.get("id"), str) and finding["id"].strip():
        keys.append("id:" + norm(finding["id"]))
    return keys


def restore_findings(state):
    if "known_findings" not in state:
        known = set()
        for prior in state["rounds"]:
            if prior["ingested"]:
                for item in prior["items"]:
                    for line in Path(item["out"]).read_text().splitlines():
                        if line.strip():
                            known.update(finding_keys(state, item, json.loads(line)))
        state["known_findings"] = sorted(known)


def ingest(state, number):
    current = state["rounds"][-1]
    if current["number"] != number or current["ingested"]:
        raise ValueError("ingest requires the current, not-yet-ingested round")
    before = len(state["scheduled"])
    # Read every receipt before mutating; missing/malformed output never means DRY.
    rows = [(item, json.loads(line)) for item in current["items"]
            for line in Path(item["out"]).read_text().splitlines() if line.strip()]
    restore_findings(state)
    known = set(state["known_findings"])
    new_findings = 0
    for item, finding in rows:
        keys = finding_keys(state, item, finding)
        if keys and not known.intersection(keys):
            new_findings += 1
        known.update(keys)
    state["known_findings"] = sorted(known)
    counts = Counter(item["key"] for item, _ in rows)
    restore_counts(state)
    for item in current["items"]:
        totals = state["finding_counts"]
        totals[item["target"]] = totals.get(item["target"], 0) + counts[item["key"]]
        if item["kind"] == "mine" and item["target"] not in state["mined"]:
            state["mined"].append(item["target"])
    for item, finding in rows:
        parent, target = item["key"], finding.get("target", item["target"])
        for followup in array(finding, "followups"):
            enqueue(state, followup["kind"], followup["target"], followup["why"], parent)
        if "verified" in finding:
            if type(finding["verified"]) is not bool:
                raise ValueError("verified must be true or false")
            claim = text(finding.get("claim", item["why"] if item["kind"] == "verify"
                                     else finding.get("title")))
            key = key_for("verify", text(target), claim)
            if finding["verified"]:
                state["unverified"].pop(key, None)
            else:
                key = enqueue(state, "verify", target, claim, parent)
                state["unverified"][key] = claim
        for question in array(finding, "new_questions"):
            question = " ".join(text(question).split())
            qkey = norm(question)
            if qkey not in state["questions"]:
                state["questions"][qkey] = dict(text=question, round=number,
                    finding=text(finding["id"]), session=item["target"], parent_key=parent,
                    processed=False)
    current.update(ingested=True, new_findings=new_findings, new_keys=len(state["scheduled"]) - before,
                   unverified=len(state["unverified"]))
    dry = bool(current["items"]) and new_findings == 0 and current["new_keys"] == 0 and not state["unverified"]
    # A question awaiting the bank and carried work both prevent premature synthesis.
    if any(not q["processed"] for q in state["questions"].values()) or state["pending"]:
        dry = False
    current["dry"] = dry
    state["dry_streak"] = state["dry_streak"] + 1 if dry else 0
    if state["dry_streak"] >= 2:
        state.update(status="DRY_STOP", stop_reason="two-dry-rounds")


STOPWORDS = set("""a about above after again against all also am an and any are as at be
because been before being below between both but by can could did do does doing down during
 each few for from further had has have having he her here hers herself him himself his how
 i if in into is it its itself just me more most my myself no nor not now of off on once only
 or other our ours ourselves out over own same she should so some such than that the
 their theirs them themselves then there these they this those through to too under until up
 very was we were what when where which while who whom why will with would you your yours
 yourself yourselves""".split())
CONTENT_FIELDS = {"text", "summary", "content", "message", "claim", "detail", "output", "error", "outcome"}


def tokens(value):
    return {w for w in re.findall(r"\w+", norm(value)) if len(w) >= 3 and w not in STOPWORDS}


def string_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from string_values(child)
    elif isinstance(value, list):
        for child in value:
            yield from string_values(child)


def session_mapping(state):
    aliases = {}
    def add(alias, label):
        if isinstance(alias, str) and alias:
            aliases.setdefault(alias, set()).add(label)
    for label, session in state["sessions"].items():
        add(label, label)
        for field in ("unit_id", "session_id", "src", "raw_path", "path"):
            add(session.get(field), label)
        if label.startswith("codex/"):
            add(label.removeprefix("codex/"), label)
        else:
            suffix = label.rsplit("/", 1)[-1]
            if re.fullmatch(r"[0-9a-fA-F]{8}", suffix):
                add("uuid8:" + suffix.lower(), label)
    return aliases


def select_sessions(state, question, index, sample_size, seed, min_shared=2):
    """Join P0A rows explicitly; search content values, then blind-sample the corpus.

    Joins prefer unit_id, raw_path/src, then native session_id (UUID prefix or
    Codex rollout stem). Unmatched/ambiguous rows are counted, never discarded silently.
    """
    words = tokens(question)
    matches = set()
    aliases = session_mapping(state)
    joined = unmatched = 0
    for line in index.read_text().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        candidates = set()
        for field in ("unit_id", "raw_path", "src", "path", "label", "session_id", "session"):
            identity = row.get(field)
            if not isinstance(identity, str):
                continue
            resolved = set(aliases.get(identity, set()))
            if field in {"session_id", "session"} and re.fullmatch(r"[0-9a-fA-F-]{36}", identity):
                resolved.update(aliases.get("uuid8:" + identity[:8].lower(), set()))
            if resolved:
                candidates = resolved
                break
        if len(candidates) != 1:
            unmatched += 1
            continue
        joined += 1
        body = " ".join(text for field in CONTENT_FIELDS for text in string_values(row.get(field)))
        if len(words & tokens(body)) >= min_shared:
            matches.update(candidates)
    state["index_join"] = dict(matched=joined, unmatched=unmatched)
    print(f"index_join matched={joined} unmatched={unmatched}", file=sys.stderr)
    if joined == 0:
        raise ValueError("index has zero rows joined to the manifest")
    others = sorted(set(state["sessions"]) - matches)
    rng = random.Random(f"{seed}:{norm(question)}")
    sample = rng.sample(others, min(sample_size, len(others)))
    return sorted(matches), sorted(sample)


def questions(state, bank, index, sample_size=1, seed=0, min_shared=2):
    with bank.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.seek(0)
        existing = handle.read()
        known = {norm(re.sub(r"^(?:[-*] |[A-Z]\d+[.)] )", "", line).split(" <!--")[0])
                 for line in existing.splitlines() if line.strip()}
        additions = []
        for qkey, q in state["questions"].items():
            if q["processed"]:
                continue
            # The provenance marker also recovers an append before a state-save crash.
            marker = f"weave-question:{state['run_id']}:" + key_for("regather", "bank", qkey)
            if qkey not in known or marker in existing:
                if marker not in existing:
                    additions.append(f"- {q['text']} <!-- {marker}; round={q['round']}; "
                                     f"finding={q['finding']}; session={q['session']} -->\n")
                state["bank_growth"] += 1
                matches, sample = select_sessions(state, q["text"], index, sample_size, seed, min_shared)
                q["selection"] = dict(index=str(index), seed=seed, matches=matches, blind_sample=sample, join=state["index_join"], min_shared=min_shared)
                for label in matches + sample:
                    enqueue(state, "regather", label, q["text"], q["parent_key"])
            q["processed"] = True
        if additions:
            if "## H. Added during the run" not in existing:
                handle.write("\n## H. Added during the run\n")
            handle.writelines(additions)
            handle.flush()


SIDECARS = ("answers", "denominator", "children")


def sidecar_paths(out):
    """The miner contract's per-item files beside the findings file (run-lifecycle.md, dispatch step 4)."""
    base = out[:-len(".jsonl")] if out.endswith(".jsonl") else out
    return {name: f"{base}.{name}.json" for name in SIDECARS}


def _read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def item_complete(item):
    """True only when findings, answers, denominator and children all exist and parse.

    Empty findings are a valid receipt; a reader that died halfway leaves a file
    missing or unparseable and stays missing, never dry.
    """
    try:
        rows = [json.loads(line) for line in Path(item["out"]).read_text().splitlines() if line.strip()]
    except (OSError, ValueError):
        return False
    paths = sidecar_paths(item["out"])
    answers, denominator, children = (_read_json(paths[name]) for name in SIDECARS)
    return (all(isinstance(row, dict) for row in rows)
            and isinstance(answers, dict) and bool(answers)
            and isinstance(denominator, dict)
            and all(isinstance(denominator.get(k), str) and denominator[k] for k in ("session", "model"))
            and type(denominator.get("user_messages")) is int and denominator["user_messages"] >= 0
            and isinstance(children, list) and all(isinstance(child, dict) for child in children))


def snapshot(state):
    """Compact read-only view for a workflow helper: the current round, each item's manifest
    context and file paths, and which items lack complete miner files on disk."""
    current = state["rounds"][-1] if state["rounds"] else {}
    items = []
    for item in current.get("items", []):
        label, seen = item["target"], set()
        while label in state["scheduled"] and label not in seen:  # redteam targets are item keys
            seen.add(label)
            label = state["scheduled"][label]["target"]
        session = state["sessions"].get(label)
        entry = {k: item[k] for k in ("key", "kind", "target", "why", "out")}
        entry.update(sidecar_paths(item["out"]))
        entry["session"] = None if session is None else {
            k: v for k, v in session.items() if k not in ("out", *SIDECARS)}
        entry["prior"] = [i["out"] for r in state["rounds"][:-1] for i in r["items"]
                          if i["key"] == item["target"]]
        items.append(entry)
    return dict(status=state["status"], stop_reason=state.get("stop_reason"),
                dry_streak=state["dry_streak"], round=current.get("number"),
                ingested=current.get("ingested"), items=items,
                missing=[item["key"] for item in items if not item_complete(item)],
                unverified=len(state["unverified"]),
                questions_pending=sum(not q["processed"] for q in state["questions"].values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init", "next", "ingest", "status", "questions", "round"])
    parser.add_argument("--workdir", type=Path, required=True)
    parser.add_argument("--round", type=int)
    parser.add_argument("--bank", type=Path)
    parser.add_argument("--index", type=Path, help="condensed JSONL index (default: WORKDIR/condensed-index.jsonl)")
    parser.add_argument("--blind-sample-size", type=int, default=1)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--min-shared", type=int, default=2)
    parser.add_argument("--max-items-per-round", type=int, default=0)
    parser.add_argument("--max-rounds", type=int, default=0)
    parser.add_argument("--confirmation-top-n", type=int, default=5)
    parser.add_argument("--confirmation-spot-checks", type=int, default=3)
    args = parser.parse_args()
    args.workdir = args.workdir.resolve()
    loop = args.workdir / "loop"
    path = loop / "state.json"
    if args.command == "round":
        # Read-only: no folder, no lock. state.json is only ever replaced atomically.
        try:
            print(json.dumps(snapshot(json.loads(path.read_text()))))
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f"weave-loop: {error}", file=sys.stderr)
            return 2
        return 0
    loop.mkdir(parents=True, exist_ok=True)
    try:
        with (loop / ".lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if args.command == "init":
                if path.exists() or min(args.max_items_per_round, args.max_rounds) < 0:
                    raise ValueError("already initialized or negative backstop")
                if min(args.confirmation_top_n, args.confirmation_spot_checks) < 1:
                    raise ValueError("confirmation sizes must be positive")
                state = init(args)
            else:
                state = json.loads(path.read_text())
                if args.command != "status" and state["status"] != "RUNNING":
                    raise ValueError(f"loop is {state['status']}")
                if args.command == "next":
                    next_round(state, args)
                elif args.command == "ingest":
                    ingest(state, args.round)
                elif args.command == "questions":
                    if not args.bank:
                        raise ValueError("questions requires --bank")
                    if args.blind_sample_size < 0 or args.min_shared < 1:
                        raise ValueError("sample size must be nonnegative and min-shared positive")
                    questions(state, args.bank, args.index or args.workdir / "condensed-index.jsonl",
                              args.blind_sample_size, args.seed, args.min_shared)
            if args.command != "status":
                temporary = path.with_suffix(".new")
                temporary.write_text(json.dumps(state, indent=2) + "\n")
                temporary.replace(path)
            print(json.dumps(state, indent=2))
            if state["status"] == "DRY_STOP":
                print("SYNTHESIZE")
            if state["status"] == "BACKSTOP_HIT":
                print("BACKSTOP_HIT: pending items:", file=sys.stderr)
                for key in state["pending"]:
                    print(json.dumps(state["scheduled"][key]), file=sys.stderr)
                return 3
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        print(f"weave-loop: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
