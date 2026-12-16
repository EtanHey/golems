#!/usr/bin/env python3
"""Reconcile local opaque publication, reaction and playback projections. See feedback-index.md."""

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

SOURCES = ("manifest", "publications", "feedback", "playback")
COUNTS = {"answer": "answers", "note": "notes", "mark": "marks", "voice": "recordings"}


def require(condition):
    if not condition:
        raise ValueError("invalid projection")


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def fields(row, names):
    require(isinstance(row, dict) and row.keys() == set(names.split()))


def number(value, minimum=1):
    require(type(value) is int and minimum <= value < 2**63)


def key(value, allow_unknown=False):
    require(isinstance(value, list) and len(value) == 5)
    for part in value[:4]:
        number(part)
    if not allow_unknown or value[4] is not None:
        number(value[4])
    return tuple(value)


def validate_publication(row, cutoff):
    fields(row, "key state published targets")
    key(row["key"])
    require(
        row["state"]
        in ("active", "superseded", "unavailable", "deleted_attested", "unauthorized", "unresolved")
    )
    if row["published"] is not None:
        number(row["published"], 0)
        require(row["published"] <= cutoff)
    require(isinstance(row["targets"], list))
    clips = set()
    for target in row["targets"]:
        fields(target, "card round clip duration start end")
        for name, value in target.items():
            number(value, 0 if name == "start" else 1)
        require(target["start"] < target["end"] <= target["duration"])
        require(target["clip"] not in clips)
        clips.add(target["clip"])
    row["targets"].sort(key=lambda t: t["clip"])


def validate_event(row, kind, cutoff):
    if kind == "feedback":
        fields(row, "key card round clip kind entity version at deleted via transcript")
        for name in ("via", "entity", "version"):
            number(row[name])
        require(row["kind"] in COUNTS and type(row["deleted"]) is bool)
        if row["kind"] == "voice":
            require(row["transcript"] in ("available", "pending", "missing", "unknown"))
        else:
            require(row["transcript"] is None)
        if not all(row[name] is None for name in ("card", "round", "clip")):
            for name in ("card", "round", "clip"):
                number(row[name])
    else:
        fields(row, "key clip start end at source")
        require(row["source"] in ("exact", "coalesced", "latest_card", "seek", "unavailable"))
        number(row["clip"])
        if row["source"] == "unavailable":
            require(row["start"] is None and row["end"] is None and row["at"] is None)
        else:
            number(row["start"], 0)
            number(row["end"], 0)
            require(row["start"] == row["end"] if row["source"] == "seek" else row["start"] < row["end"])
    key(row["key"], allow_unknown=True)
    if row["at"] is not None:
        number(row["at"], 0)
        require(row["at"] <= cutoff)


def read_inputs(paths, issues):
    feeds = {}
    for i, kind in enumerate(SOURCES):
        if i >= len(paths):
            issues[kind + "_absent"] += 1
            feeds[kind] = dict(rows=[], covered=[], status="absent")
            continue
        data = json.loads(Path(paths[i]).read_text(encoding="utf8"), object_pairs_hook=unique_object)
        is_feed = i >= 2
        fields(data, "schema kind cutoff expected rows status" + (" covered" if is_feed else ""))
        require(type(data["schema"]) is int and data["schema"] == 1 and data["kind"] == kind)
        number(data["cutoff"], 0)
        require(i == 0 or data["cutoff"] == feeds["manifest"]["cutoff"])
        number(data["expected"], 0)
        require(data["status"] in ("complete", "partial", "capped", "absent"))
        require(isinstance(data["rows"], list))
        if data["status"] != "complete":
            issues[kind + "_" + data["status"]] += 1
        if data["expected"] != len(data["rows"]):
            issues[kind + "_count"] += 1
        if is_feed:
            require(isinstance(data["covered"], list))
            covered = {key(k) for k in data["covered"]}
            require(len(covered) == len(data["covered"]))
            data["covered"] = covered
        require(data["status"] != "absent" or not (data["rows"] or data.get("covered")))
        for row in data["rows"]:
            if is_feed:
                validate_event(row, kind, data["cutoff"])
            else:
                validate_publication(row, data["cutoff"])
        feeds[kind] = data
    return feeds


def publications(feeds, issues, unresolved):
    inventories = []
    for name in SOURCES[:2]:
        inventory = {}
        conflicts = set()
        for row in feeds[name]["rows"]:
            k = tuple(row["key"])
            if k in inventory and inventory[k] != row:
                conflicts.add(k)
            inventory[k] = row
        for k in conflicts:
            issues[name + "_conflict"] += 1
            inventory[k] = dict(key=k, published=None, state="unresolved", targets=[])
        unresolved.extend(
            dict(feed=name, reason="conflict", row=row)
            for row in feeds[name]["rows"]
            if tuple(row["key"]) in conflicts
        )
        inventories.append(inventory)
    manifest, projection = inventories
    if not manifest:
        issues["empty_manifest"] += 1
    for k in projection.keys() - manifest.keys():
        issues["publication_orphan"] += 1
        unresolved.append(dict(feed="publications", reason="orphan", row=projection[k]))
    for k, pub in manifest.items():
        if k not in projection:
            issues["publication_missing"] += 1
        elif pub != projection[k]:
            issues["publication_mismatch"] += 1
            unresolved.append(dict(feed="publications", reason="mismatch", row=projection[k]))
        if pub["state"] in ("unresolved", "unauthorized", "unavailable") or pub["published"] is None:
            issues["publication_uncertain"] += 1
    return manifest, projection


def attach(name, feed, pubs, issues, unresolved):
    """Only an explicit, fully scoped revision may own an event."""
    rows = defaultdict(list)
    measured = set(feed["covered"]) & pubs.keys()
    if feed["status"] != "complete" or issues[name + "_count"]:
        measured.clear()
    for k in set(feed["covered"]) - pubs.keys():
        issues[name + "_coverage_orphan"] += 1
    pages = defaultdict(set)
    targets = {}
    for k, pub in pubs.items():
        pages[k[:-1]].add(k)
        targets[k] = {t["clip"]: t for t in pub["targets"]}
    for row in feed["rows"]:
        k = tuple(row["key"])
        target = targets.get(k, {}).get(row["clip"])
        if k[-1] is None:
            reason = "ambiguous"
            measured.difference_update(pages.get(k[:-1], ()))
        elif k not in pubs:
            reason = "orphan"
        elif (
            pubs[k]["published"] is not None
            and row["at"] is not None
            and row["at"] < pubs[k]["published"]
        ):
            reason = "prepublication"
        elif row["clip"] is not None and not target:
            reason = "target"
        elif (
            name == "feedback"
            and target
            and (row["card"], row["round"]) != (target["card"], target["round"])
        ):
            reason = "target"
        elif (
            name == "playback" and row["source"] in ("exact", "seek") and row["end"] > target["duration"]
        ):
            reason = "duration"
        else:
            rows[k].append(row)
            if row["clip"] is None:
                issues["feedback_unlinked"] += 1
            continue
        issues[name + "_" + reason] += 1
        unresolved.append(dict(feed=name, reason=reason, row=row))
        measured.discard(k)
    return rows, measured


def union(intervals):
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def covers(target, intervals):
    return any(start <= target["start"] and end >= target["end"] for start, end in intervals)


def exposure(targets, plays, measured):
    by_clip = defaultdict(list)
    for play in plays:
        by_clip[play["clip"]].append(play)
    flags = sorted({p["source"] for p in plays})
    known = 0
    evidence = {}
    clips_measured = 0
    for target in targets:
        clip = target["clip"]
        records = by_clip[clip]
        exact = [r for r in records if r["source"] == "exact"]
        spans = union((r["start"], r["end"]) for r in exact)
        known += sum(end - start for start, end in spans)
        if measured and all(r["source"] in ("exact", "seek") for r in records):
            clips_measured += 1
        if covers(target, spans):
            evidence[clip] = (target, exact)
    reliable = clips_measured == len(targets) and bool(targets)
    return evidence, dict(
        clips_total=len(targets) or None,
        clips_measured=clips_measured,
        covered_ms=known if reliable else None,
        known_ms=known if clips_measured or known else None,
        sources=flags,
    )


def order(evidence, at, measured):
    """Compare completion of the target against this particular reaction."""
    if not evidence:
        return "unknown"
    if at is None:
        return "ambiguous"
    target, exact = evidence
    before = union((r["start"], r["end"]) for r in exact if r["at"] is not None and r["at"] < at)
    if covers(target, before):
        return "before"
    possible = union((r["start"], r["end"]) for r in exact if r["at"] is None or r["at"] <= at)
    if not measured or covers(target, possible):
        return "ambiguous"
    return "after"


def histories(rows, issues, unresolved, totals):
    groups = defaultdict(list)
    for row in rows:
        groups[row["kind"], row["entity"]].append(row)
    for identity, events in sorted(groups.items()):
        versions = {}
        copies = defaultdict(set)
        conflict = False
        for event in events:
            version = event["version"]
            canonical = {name: value for name, value in event.items() if name != "via"}
            if version in versions and versions[version] != canonical:
                conflict = True
            versions[version] = canonical
            copies[version].add(event["via"])
        times = [versions[v]["at"] for v in sorted(versions) if versions[v]["at"] is not None]
        if conflict or times != sorted(times):
            reason = "conflict"
        elif max(versions) != len(versions):
            reason = "gap"
        else:
            totals["mirrors"] += len(events) - len(versions)
            yield identity, [dict(versions[v], via=sorted(copies[v])) for v in sorted(versions)]
            continue
        issues["feedback_" + reason] += 1
        unresolved.extend(dict(feed="feedback", reason=reason, row=e) for e in events)
        yield identity, None


def tier(kind, event, proof):
    if proof:
        return "range"
    if event["clip"] is None:
        return "unknown"
    if kind == "answer":
        return "answer"
    if kind in ("voice", "note"):
        return "note"
    return "unknown"


def reconcile(paths):
    issues = Counter()
    feeds = read_inputs(paths, issues)
    unresolved, index, coverage = [], [], []
    pubs, projected = publications(feeds, issues, unresolved)
    feedback, f_ok = attach("feedback", feeds["feedback"], pubs, issues, unresolved)
    playback, p_ok = attach("playback", feeds["playback"], pubs, issues, unresolved)
    totals = Counter(
        revisions=len(pubs), entities=0, versions=0, mirrors=0, feedback_measured=0, play_measured=0
    )
    for k, pub in sorted(pubs.items()):
        evidence, play = exposure(pub["targets"], playback[k], k in p_ok)
        measured = play["covered_ms"] is not None
        counts = dict.fromkeys((*COUNTS.values(), "transcripts", "tombstones"), 0)
        tiers = {t["clip"]: "range" if t["clip"] in evidence else "unknown" for t in pub["targets"]}
        for (kind, entity), events in histories(feedback[k], issues, unresolved, totals):
            if events is None:
                f_ok.discard(k)
                continue
            latest = events[-1]
            for event in events:
                proof = evidence.get(event["clip"])
                event["order"] = order(proof, event["at"], measured)
                event["tier"] = tier(kind, event, proof)
                clip = event["clip"]
                if clip is not None and not event["deleted"]:
                    if tiers[clip] == "unknown" or (tiers[clip] == "note" and event["tier"] == "answer"):
                        tiers[clip] = event["tier"]
            index.append(dict(key=k, kind=kind, entity=entity, tier=latest["tier"], history=events))
            totals["entities"] += 1
            totals["versions"] += len(events)
            if latest["deleted"]:
                counts["tombstones"] += 1
            else:
                counts[COUNTS[kind]] += 1
                counts["transcripts"] += int(latest["transcript"] == "available")
                if kind == "voice" and latest["transcript"] != "available":
                    issues["transcript_" + latest["transcript"]] += 1
        totals.update(counts)
        totals["feedback_measured"] += int(k in f_ok)
        totals["play_measured"] += int(measured)
        if k not in f_ok:
            issues["feedback_unmeasured"] += 1
        if not measured:
            issues["playback_unmeasured"] += 1
        coverage.append(
            dict(
                key=k,
                state=pub["state"],
                published=pub["published"],
                publication_match=pub == projected.get(k),
                feedback_measured=k in f_ok,
                play_measured=measured,
                target_tiers=Counter(tiers.values()),
                **play,
                **(counts if k in f_ok else dict.fromkeys(counts)),
            )
        )
    sources = {
        name: dict(status=data["status"], expected=data.get("expected"), received=len(data["rows"]))
        for name, data in feeds.items()
    }
    return dict(
        schema=1,
        cutoff=feeds["manifest"]["cutoff"],
        complete=not issues,
        issues=issues,
        sources=sources,
        totals=totals,
        coverage=coverage,
        index=index,
        unresolved=sorted(unresolved, key=lambda r: json.dumps(r, sort_keys=True)),
    )


def main(paths):
    if paths == ["--help"]:
        print("feedback-index.py MANIFEST [PUBLICATIONS [FEEDBACK [PLAYBACK]]]")
        return 0
    try:
        require(1 <= len(paths) <= 4)
        result = reconcile(paths)
    except (OSError, ValueError, TypeError, RecursionError):
        print("Invalid input. See feedback-index.md for schema v1.", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
