#!/usr/bin/env python3
"""weave-run.py — reproducible orchestrator for a weave over recent sessions.

This is the committed version of the 2026-05-29 harness (`weave_orchestrate.py`).
It exists so a weave is never again untracked WIP: discover → prepare → batches
→ aggregate are all here, parameterized by a time window and a workdir.

Delegation model (the orchestrator wields this; workers do the mining):
  - ONE miner agent = ONE session (not five shards of one session).
  - Parallelism = N different sessions at once (default batch size 10).
  - Centerpiece sessions (the orchestrator's own JSONLs) are mined first/deepest.

Subcommands:
  discover  --hours 24 --workdir DIR [--centerpiece-repo orchestrator]
              scan ~/.claude/projects + ~/.codex/sessions for JSONLs modified in
              the window → workdir/corpus-manifest.json
  discover  --hours 0 --workdir DIR --domain-manifest FILE --t3-metadata EXPORT
              --domain-config MAP   reconcile using the census inputs
              [--partition LEDGER --partition-sha256 HEX]
              import only proved clean families. For a
              census without an export replace --t3-metadata EXPORT with
              --t3 unavailable (partition only). See domain_partition.py.
  prepare   --workdir DIR [--digest-min-mb 0.5]
              per session: (large Claude) run session-miner.py → digest, then
              prepare-mine-context.py → workdir/mine-context/<label>.md
  show-line --workdir DIR --label LABEL (--line N | --find TEXT)
              read one decoded JSONL line or list literal matches by line number
  batches   --workdir DIR [--size 10]
              centerpieces-first batch plan → workdir/batch-manifest.json
  status    --workdir DIR
              which sessions have findings files yet (done vs need)
  aggregate --workdir DIR [--tokens N] [--title T]
              run weave-ledger.py over workdir/findings → ACTION-LEDGER.md + ledger.json

Layout under --workdir:
  corpus-manifest.json  digests/  mine-context/  findings/  ACTION-LEDGER.md  ledger.json
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import math
import os
import re
import runpy
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from graphlib import TopologicalSorter
from pathlib import Path

from domain_source import CopyIndex, SourceError, decoded_records, primary_lines, range_plan

HERE = Path(__file__).resolve().parent
SESSION_MINER = HERE.parent.parent / "skill-creator" / "scripts" / "session-miner.py"
PREP = HERE / "prepare-mine-context.py"
LEDGER = HERE / "weave-ledger.py"

CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"
CODEX_SESSIONS = Path.home() / ".codex" / "sessions"


# ---------------------------------------------------------------- discover ---
def claude_label(jsonl: Path) -> str:
    slug = re.sub(r"^-Users-.+?-Gits-", "", jsonl.parent.name)
    slug = re.sub(r"^-Users-[^-]+-", "", slug)
    return f"{slug}/{jsonl.stem[:8]}"


def codex_label(jsonl: Path) -> str:
    return f"codex/{jsonl.stem}"


def _is_noise_session(path) -> bool:
    """Workflow-internal sub-agent journals are NOT real sessions — their
    content is already in the parent session, and mining them double-counts +
    inflates the corpus (2026-06-01: 90 of 127 'sessions' were these). Skip any
    path under a `subagents/` dir (covers `subagents/agent-*` and
    `subagents/workflows/wf_*/agent-*`)."""
    return "subagents" in path.parts


def _utc(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("domain timestamp lacks a time zone")
    return stamp.astimezone(timezone.utc)


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate domain field")
    return fields


def _tracking_evidence(metadata, config, receipt, cutoff):
    """Index every export key, intersecting half-open folder and domain intervals."""
    from condense import domain_map_digest, native_key, scoped_value

    domain = json.loads(config.read_text(), object_pairs_hook=_unique_fields)
    if (type(domain["schema_version"]) is not int or domain["schema_version"] != 1 or
            domain["domain"] != receipt["domain"] or not isinstance(domain["paths"], list) or
            not isinstance(domain.get("aliases", []), list) or
            domain_map_digest(domain, receipt.get("mac"), receipt.get("roots")) != receipt["map_sha256"]):
        raise ValueError("mismatched census inputs")

    def interval(spec):
        path = spec["path"]
        if not isinstance(path, str) or not path.startswith(("/", "~/")):
            raise ValueError("invalid tracking path")
        start = _utc(spec["start"]) if spec.get("start") is not None else None
        end = _utc(spec["end"]) if spec.get("end") is not None else None
        if start and end and start >= end:
            raise ValueError("invalid tracking interval")
        return Path(path).expanduser().resolve(), start, end

    def identity(row, extra=()):
        if (row.keys() - {"provider", "session_id", "agent_id"} - set(extra) or
                row["provider"] not in ("claude", "codex") or not row["session_id"].strip() or
                (row.get("agent_id") is not None and not row["agent_id"].strip())):
            raise ValueError("invalid export identity")
        return native_key(row["provider"], row["session_id"], row.get("agent_id"))

    # Older inventories identify the host only in admitted groups.
    mac = receipt.get("mac")
    if receipt["groups"]:
        mac = receipt["groups"][0]["mac"] if mac is None else mac
        if any(group["mac"] != mac for group in receipt["groups"]):
            raise ValueError("inconsistent domain host")
    roots = []
    for entry in domain["paths"] + domain.get("aliases", []):
        spec = entry if isinstance(entry, dict) else {"path": entry}
        active = scoped_value(spec, "path", mac)[1] if mac is not None else None
        roots.append((*interval(spec), active))
    if metadata is None:
        return {}, {}
    export = json.loads(metadata.read_text(), object_pairs_hook=_unique_fields)
    if (type(export["schema_version"]) is not int or export["schema_version"] != 1 or
            set(export) != {"schema_version", "as_of", "sessions"} or
            _utc(export["as_of"]) != cutoff or not isinstance(export["sessions"], list)):
        raise ValueError("mismatched census inputs")
    tracking, delegates = {}, {}
    for row in export["sessions"]:
        key = identity(row, ("tracked", "delegate_of"))
        if key in tracking or not isinstance(row.get("tracked", []), list):
            raise ValueError("invalid export session")
        intervals = []
        tracking[key] = row["provider"], intervals
        if row.get("delegate_of") is not None:
            delegates[key] = identity(row["delegate_of"])
        for folder in row.get("tracked", []):
            path, start, end = interval(folder)
            if start is None or folder.keys() - {"path", "start", "end"}:
                raise ValueError("invalid tracking folder")
            for root, lower, upper, active in roots:
                if not path.is_relative_to(root):
                    continue
                lo = max(start, lower) if lower else start
                hi = min(end, upper) if end and upper else end or upper
                if lo < cutoff and (hi is None or lo < hi) and (active is None or active(lo, lo)):
                    intervals.append((lo, hi))
    return tracking, delegates


def _record_time(row, payload):
    stamp = row.get("timestamp")
    if not stamp and row.get("type") in ("session_meta", "turn_context"):
        stamp = payload.get("timestamp")
    return _utc(stamp) if stamp else None


def _identity_metadata(row, payload, meta):
    from condense import metadata, obj

    # Give the selector only identity fields, never content or workspace metadata.
    identity = {k: row.get(k) for k in ("type", "sessionId", "session_id", "isSidechain", "is_subagent")}
    if isinstance(row.get("message"), dict):
        identity["message"] = {}  # Preserve the selector's harness hint without content.
    identity["payload"] = {k: payload.get(k) for k in ("id", "session_id", "isSidechain", "is_subagent")}
    if isinstance(obj(obj(payload.get("source")).get("subagent")).get("thread_spawn"), dict):
        identity["payload"]["source"] = {"subagent": {"thread_spawn": {}}}
    elif payload.get("source") in ("cli", "exec", "vscode"):
        identity["payload"]["source"] = payload["source"]
    metadata(identity, meta, set())


def _source_exclusion_empty(copy, cutoff, fingerprint, claude_roots):
    """Allow a source key only where domain_scan lacks a dated native identity."""
    from condense import claude_parent, empty_meta, obj, string

    meta = empty_meta(None)
    agent = None
    empty = True
    for line, row in decoded_records(copy, allow_empty=True):
        empty = False
        if fingerprint is not None:
            fingerprint.update(line)
        payload = obj(row.get("payload"))
        at = _record_time(row, payload)
        if at is not None and at < cutoff:
            _identity_metadata(row, payload, meta)
            agent = agent or string(row.get("agentId"))
    if meta["session_id"]:
        # domain_scan takes the provider from the input root, even when
        # no row identifies a harness. V1 exclusions cannot attest to it.
        path = Path(copy["src"]).resolve()
        claude = any(path.is_relative_to(root) for root in claude_roots)
        if agent or not claude or not (meta["is_subagent"] or claude_parent(path)):
            raise ValueError("unexpected native session identity")
    return empty


def _copy_window(copy, cutoff, provider, key, index=None, *, require_window=True, fingerprint=None):
    """Bind one copy to its native key and recover its event span before the cutoff.

    Mirror domain_scan's in-window metadata pass. Its source-id fallback for
    unidentified files cannot prove a session identity, so fail closed here.
    """
    from condense import claude_parent, declared_ids, empty_meta, native_key, obj, string

    meta = empty_meta(provider)
    child_path = claude_parent(Path(copy["src"]))
    if provider == "claude" and child_path:
        meta["is_subagent"] = True
    start = end = agent = None
    ids, agents, parents, forks = set(), set(), set(), set()
    future_only = None
    for line, row in decoded_records(copy):
        typ = row.get("type")
        payload = obj(row.get("payload"))
        at = _record_time(row, payload)
        future = at is not None and at >= cutoff
        if index is not None:
            index.add(line, row, future)
        if fingerprint is not None:
            fingerprint.update(line)
        # A wholly future exclusion still has to prove its native key.
        # Never use a future tail to establish an in-window identity.
        if not require_window:
            if future_only is None:
                future_only = future
            elif future_only and not future:
                # The leading future rows were only provisional evidence for
                # a wholly future exclusion. Discard them before binding it.
                future_only = False
                meta = empty_meta(provider)
                agent = None
                ids.clear()
                agents.clear()
                parents.clear()
                forks.clear()
        if at is None and require_window:
            continue
        if not future or future_only:
            if at is not None and not future_only:
                start, end = min(start or at, at), max(end or at, at)
            ids.update(declared_ids(row))
            if agent_id := string(row.get("agentId")):
                agents.add(agent_id)
            for source in (row, payload if typ in ("session_meta", "turn_context") else {}):
                parents.update(filter(None, (string(source.get("parent_session_id")),
                                             string(source.get("parentSessionId")))))
                if fork := string(source.get("forkedFromId")):
                    forks.add(fork)
            spawn = obj(obj(obj(payload.get("source")).get("subagent")).get("thread_spawn"))
            if parent_id := string(spawn.get("parent_thread_id")):
                parents.add(parent_id)
            _identity_metadata(row, payload, meta)
            agent = agent or string(row.get("agentId"))
    if require_window and start is None:
        raise ValueError("missing tracking window")
    sid = meta["session_id"]
    if not sid or not sid.strip() or ids != {sid}:
        raise ValueError("domain copy identity mismatch")
    # V1 exclusions omit the provider. Without export evidence the key must
    # still match a supported provider using that provider's child-id rule.
    harness = meta["harness"]
    for candidate in (harness,) if harness else ("claude", "codex"):
        shared = candidate == "claude" and (meta["is_subagent"] or child_path)
        if shared and (not agent or not agent.strip() or agents != {agent}):
            continue
        if native_key(candidate, sid, agent if shared else None) == key:
            return start, end, meta["is_subagent"], parents, forks
    raise ValueError("domain copy identity mismatch")


def _check_dispositions(units, exclusions, receipt, tracking, cutoff, *, claude_roots, partitioned=False):
    """Count distinct physical copies across both sides of selection."""
    known, sources, paths, hits = set(), set(), set(), set()
    excluded_copies = []
    mac = units[0]["mac"] if units else None

    def account(unit, *, admitted):
        key = unit["unit_id"]
        if (not re.fullmatch("[0-9a-f]{64}", key) or key in known or unit["uncertainty"] != [] or
                not isinstance(unit["copies"], list) or not unit["copies"]):
            raise ValueError("inconsistent domain disposition")
        known.add(key)
        provider, intervals = tracking.get(key, (unit["provider"] if admitted else None, ()))
        if admitted and provider != unit["provider"]:
            raise ValueError("inconsistent export provider")
        indexes, starts, ends, flags, parents, forks = {}, set(), set(), set(), set(), set()
        fingerprints = {}
        for copy in unit["copies"]:
            source, src = copy["source_id"], copy["src"]
            if (not re.fullmatch("[0-9a-f]{64}", source) or source in sources or src in paths or
                    copy.get("mac", mac) != mac or copy.get("provider", provider) != provider or
                    not Path(src).is_absolute() or not src.endswith((".jsonl", ".jsonl.gz")) or
                    type(copy["size"]) is not int or copy["size"] < 0 or
                    type(copy["mtime"]) not in (float, int) or not math.isfinite(copy["mtime"]) or
                    copy["uncertainty"] != [] or copy["adjudicate_lines"] != []):
                raise ValueError("inconsistent domain copy")
            # Exclusions do not repeat the host. A nonempty manifest fixes it.
            if mac is not None:
                identity = json.dumps([mac, src], ensure_ascii=False, separators=(",", ":"))
                if source != hashlib.sha256(identity.encode()).hexdigest():
                    raise ValueError("domain source identity mismatch")
            sources.add(source)
            paths.add(src)
            empty = False
            if admitted:
                indexes[source] = CopyIndex(compare=len(unit["copies"]) > 1)
            # Exclusions have no ranges. Bind every decoded byte without
            # imposing the admitted stream's prefix constraint.
            fingerprint = hashlib.sha256() if partitioned and not admitted else None
            if key == source:
                if admitted or key in tracking:
                    raise ValueError("missing native session identity")
                empty = _source_exclusion_empty(copy, cutoff, fingerprint, claude_roots)
            else:
                start, end, native, origins, branched = _copy_window(
                    copy, cutoff, provider, key, indexes.get(source),
                    require_window=admitted or key in tracking, fingerprint=fingerprint)
                starts.add(start)
                ends.add(end)
                flags.add(native)
                parents.update(origins)
                forks.update(branched)
                if any(lo <= end and (hi is None or start < hi) for lo, hi in intervals):
                    hits.add(key)
            if not admitted:
                if fingerprint is not None:
                    fingerprints[source] = fingerprint.hexdigest()
                excluded_copies.append(dict(unit_id=key, source_id=source, reason=unit["reason"], empty=empty))
        if admitted:
            kind = "native" if True in flags else "main" if False in flags else "unknown"
            if (starts != {_utc(unit["started_at"])} or max(ends) != _utc(unit["ended_at"]) or
                    unit["kind"] not in (kind, "delegate") or
                    len(parents) > 1 or len(forks) > 1 or {True, False} <= flags or
                    unit["is_native"] is not (True in flags)):
                raise ValueError("inconsistent domain origin or window")
            unit["plan"] = range_plan(unit, indexes)
        elif partitioned:
            unit["fingerprints"] = fingerprints

    for unit in units:
        if not isinstance(mac, str) or not mac or unit["mac"] != mac:
            raise ValueError("inconsistent domain host")
        account(unit, admitted=True)
    for excluded in exclusions:
        if excluded["reason"] != "no_match":
            raise ValueError("unexplained domain exclusion")
        account(excluded, admitted=False)
        if excluded["unit_id"] in hits:
            raise ValueError("excluded tracked session")
        if any(c["reasons"] != [] or c["operations"] != [] for c in excluded["copies"]):
            raise ValueError("excluded domain hit")
    if (receipt["physical"] != len(sources) or receipt["duplicates"] != len(sources) - len(known) or
            receipt["admitted"] != len(units) or receipt["excluded"] != len(known) - len(units)):
        raise ValueError("unbalanced domain inventory")
    if tracking.keys() - known:
        raise ValueError("unmatched export session")
    return known, hits, excluded_copies


def _check_edges(edges, known, admitted, delegates):
    """Excluded parents can explain direct hits. Only spawn edges propagate membership."""
    parents = defaultdict(dict)
    graph = TopologicalSorter()
    seen = set()
    for edge in edges:
        kind, parent, child = edge["kind"], edge["parent"], edge["child"]
        link = kind, parent, child
        if (link in seen or parent not in known or child not in known or
                kind not in ("native", "delegate", "fork") or parent == child):
            raise ValueError("invalid domain edge")
        seen.add(link)
        if kind == "fork":
            continue
        if kind in parents[child] or (parent in admitted and child not in admitted):
            raise ValueError("inconsistent domain ancestry")
        parents[child][kind] = parent
        graph.add(child, parent)
    graph.prepare()  # Refuse cycles, including in excluded components.
    if {key: links["delegate"] for key, links in parents.items() if "delegate" in links} != delegates:
        raise ValueError("inconsistent export ancestry")
    for key, unit in admitted.items():
        links = parents[key]
        if (unit["is_native"] is not ("native" in links) or
                (unit["kind"] == "delegate") != ("delegate" in links) or
                ("delegate" not in links and (unit["kind"] == "native") != unit["is_native"]) or
                ("descendant" in unit["reasons"] and not any(p in admitted for p in links.values()))):
            raise ValueError("unexplained domain ancestry")


class ClaudeRootMismatch(ValueError):
    """An explicit source override disagrees with the census."""


def _census_claude_roots(receipt, override):
    supplied = [path.expanduser().resolve() for path in override or []]
    if "roots" not in receipt:
        return supplied or [CLAUDE_PROJECTS.expanduser().resolve()]
    roots = receipt["roots"]
    if (not isinstance(roots, dict) or set(roots) != {"claude", "codex"} or
            not any(roots.values()) or not isinstance(receipt["mac"], str) or not receipt["mac"].strip() or
            any(not isinstance(paths, list) or any(not Path(p).is_absolute() for p in paths)
                for paths in roots.values())):
        raise ValueError("invalid census roots")
    recorded = list(map(Path, roots["claude"]))
    if supplied and set(supplied) != set(recorded):
        raise ClaudeRootMismatch(f"--claude-root {list(map(str, supplied))!r} disagrees with census {roots['claude']!r}")
    return recorded


def _domain_inventory(path, metadata, config, *, partition=None, partition_sha256=None, unavailable=False,
                      claude_roots=None):
    """Reconcile the v1 census before choosing any sources or touching the workdir.

    v1 has no independently verified exception list. An open tail needs a
    verified prefix and last offset, an owner and a revisit. An unmatched
    export row needs certified window evidence. Neither can be self-certified
    in coverage.json. Until those proofs exist, repair and rerun selection.
    """
    if partition is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", partition_sha256 or ""):
        raise ValueError("missing or malformed partition pin")
    if unavailable and (partition is None or metadata is not None):
        raise ValueError("unavailable requires a partition and no export")
    if not unavailable and metadata is None:
        raise ValueError("missing tracking export")
    receipt = json.loads(path.with_name("coverage.json").read_text(), object_pairs_hook=_unique_fields)
    data = path.read_bytes()
    cutoff = _utc(receipt["as_of"])
    if (type(receipt["schema_version"]) is not int or receipt["schema_version"] != 1 or
            receipt["valid"] is not True or receipt["complete"] is not (not unavailable) or
            receipt["t3"] != ("unavailable" if unavailable else "available") or
            not isinstance(receipt["domain"], str) or
            not receipt["domain"].strip() or not isinstance(receipt["groups"], list) or
            not re.fullmatch("[0-9a-f]{64}", receipt["map_sha256"]) or
            receipt["decoders"] != ["jsonl", "jsonl.gz"] or
            receipt["sha256"] != hashlib.sha256(data).hexdigest()):
        raise ValueError("invalid or incomplete domain inventory")
    gaps = ("unmatched", "outside_root", "parse_errors", "uncertain_units", "unresolved_edges", "open_tail")
    # Earlier v1 receipts have no breakdown. Once present it must be
    # complete, and neither class of unmatched row is a certified exception.
    breakdown = ("unexplained", "future_only", "missing_fork_sources")
    if any(k in receipt for k in breakdown + ("unresolved_edge_reasons", "reconciliation_required")):
        if receipt["reconciliation_required"] is not True or receipt["unresolved_edge_reasons"] != {}:
            raise ValueError("inconsistent reconciliation evidence")
        gaps += breakdown
    if unavailable:
        # The selector records unknown tracking counts as null. Never turn
        # these into measured zeroes or mark the whole census complete.
        unknown = {"unmatched", "unexplained", "future_only"}
        if any(receipt[k] is not None for k in gaps if k in unknown):
            raise ValueError("inconsistent unavailable tracking counts")
        gaps = tuple(k for k in gaps if k not in unknown)
    for field in gaps + ("physical", "admitted", "excluded", "duplicates", "undated_rows"):
        if type(receipt[field]) is not int or receipt[field] < 0:
            raise ValueError("invalid domain count")
    if any(receipt[field] for field in gaps):
        raise ValueError("unresolved domain inventory")

    tracking, delegates = _tracking_evidence(metadata, config, receipt, cutoff)
    admitted = {}
    groups = Counter()
    units = [json.loads(line, object_pairs_hook=_unique_fields) for line in data.splitlines()]
    with path.with_name("exclusions.jsonl").open() as exclusions:
        exclusions_iter = (json.loads(line, object_pairs_hook=_unique_fields) for line in exclusions)
        excluded_units = list(exclusions_iter) if partition is not None else exclusions_iter
        roots = _census_claude_roots(receipt, claude_roots)
        known, hits, excluded = _check_dispositions(
            units, excluded_units, receipt, tracking, cutoff, claude_roots=roots, partitioned=partition is not None)
    for unit in units:
        start, end = _utc(unit["started_at"]), _utc(unit["ended_at"])
        if (type(unit["schema_version"]) is not int or unit["schema_version"] != 1 or
                unit["as_of"] != receipt["as_of"] or unit["domain"] != receipt["domain"] or
                not start <= end < cutoff or unit["month"] != start.strftime("%Y-%m") or
                unit["provider"] not in ("claude", "codex") or
                unit["kind"] not in ("main", "native", "delegate", "unknown")):
            raise ValueError("inconsistent domain unit")
        direct = set()
        operations = []
        for copy in unit["copies"]:
            names = {op["name"] for op in copy["operations"]}
            if (not names <= {"build", "publish", "answers"} or
                    set(copy["reasons"]) - {"cwd"} != names):
                raise ValueError("inconsistent domain operations")
            operations.extend(copy["operations"])
            direct.update(copy["reasons"])
        if unit["unit_id"] in hits:
            direct.add("tracked")
        if unit["operations"] != operations or unit["reasons"] != sorted(direct or {"descendant"}):
            raise ValueError("unexplained domain membership")
        admitted[unit["unit_id"]] = unit
        groups[unit["mac"], unit["provider"], unit["kind"], unit["month"]] += 1
    for group in receipt["groups"]:
        index = group["mac"], group["provider"], group["kind"], group["month"]
        if type(group["count"]) is not int or groups.pop(index, None) != group["count"]:
            raise ValueError("inconsistent domain group")
    if groups:
        raise ValueError("missing domain group")
    with path.with_name("edges.jsonl").open() as stream:
        edges = [json.loads(line, object_pairs_hook=_unique_fields) for line in stream]
        _check_edges(edges, known, admitted, delegates)
    if partition is not None:
        from domain_partition import validate_partition
        ledger = partition.read_bytes()
        if hashlib.sha256(ledger).hexdigest() != partition_sha256.lower():
            raise ValueError("partition pin mismatch")
        document = json.loads(ledger, object_pairs_hook=_unique_fields)
        if _utc(document["cutoff"]) != cutoff:
            raise ValueError("partition cutoff mismatch")
        clean, counts = validate_partition(document, admitted, excluded_units, edges, cutoff)
        receipt["partition"] = dict(counts, sha256=partition_sha256)
        if unavailable:
            receipt["tracking_only"] = "UNMEASURED"
        admitted = {key: admitted[key] for key in sorted(clean)}
    return receipt, admitted, edges, excluded


def discover_domain(args):
    if args.exclude_self is not None:
        raise ValueError("--exclude-self is unsupported for domain discovery. Remove it or use time-window discovery.")
    try:
        receipt, units, edges, excluded = _domain_inventory(
            args.domain_manifest, args.t3_metadata, args.domain_config, partition=args.partition,
            partition_sha256=args.partition_sha256, unavailable=args.t3 == "unavailable",
            claude_roots=args.claude_root)
    except ClaudeRootMismatch:
        raise
    except SourceError:
        if args.partition is None:
            raise
        raise ValueError("invalid or incomplete domain inventory") from None
    except (AttributeError, KeyError, OSError, OverflowError, RuntimeError, TypeError, ValueError):
        raise ValueError("invalid or incomplete domain inventory") from None
    sessions = {}
    for key, unit in sorted(units.items()):
        plan = unit["plan"]
        primary = plan["ranges"][0]["primary"]
        copy = next(c for c in unit["copies"] if c["source_id"] == primary)
        size = 0
        for span in plan["ranges"]:
            start, end = span["bytes"][span["primary"]]
            size += end - start
        # src is the first primary for compatibility. Only ranges describe
        # the complete ordered stream when branches diverge.
        uncertainty = list(unit["uncertainty"])
        if sum(span["start"] == 0 for span in plan["ranges"]) > 1:
            uncertainty.append(f"{key}: no shared first event")
        copies = sorted(unit["copies"], key=lambda c: c["source_id"])
        sessions[key] = dict(label=key, source=unit["provider"], src=copy["src"],
                             source_id=primary, copies=copies, mac=unit["mac"],
                             kind=unit["kind"], is_native=unit["is_native"], month=unit["month"],
                             size=size, mtime=copy["mtime"], centerpiece=False,
                             uncertainty=uncertainty, **plan)
        if size == plan["decoded"][primary]["size"] and all(span["primary"] == primary for span in plan["ranges"]):
            sessions[key]["decoded_sha256"] = plan["decoded"][primary]["sha256"]
        if args.partition is not None:
            sessions[key]["partition_digest"] = unit["partition_digest"]
        if args.t3 == "unavailable":
            sessions[key]["coverage"] = "delegated descendants UNMEASURED"
    wd = Path(args.workdir)
    wd.mkdir(mode=0o700, parents=True, exist_ok=True)
    manifest = dict(sessions=list(sessions.values()), deliberate_exclusions=[], coverage=receipt,
                    edges=edges, excluded_copies=excluded)
    with tempfile.TemporaryDirectory(dir=wd) as stage:
        staged = Path(stage) / "corpus-manifest.json"
        staged.touch(mode=0o600)
        staged.write_text(json.dumps(manifest, indent=2))
        staged.replace(wd / staged.name)
    print(f"DISCOVERED {len(sessions)} sessions from domain inventory")
    return 0


def discover(args) -> int:
    census = [getattr(args, name, None) for name in ("domain_manifest", "t3_metadata", "domain_config")]
    if args.partition is not None or args.partition_sha256 is not None or args.t3 is not None:
        if not args.partition or not args.domain_manifest or not args.domain_config:
            raise ValueError("invalid or incomplete domain inventory")
        return discover_domain(args)
    if any(census) or args.claude_root:
        if not all(census):
            raise ValueError("domain discovery requires --domain-manifest, --t3-metadata and --domain-config")
        return discover_domain(args)
    cutoff = time.time() - args.hours * 3600
    exclude_self = getattr(args, "exclude_self", None)
    sessions = []
    for jsonl in CLAUDE_PROJECTS.glob("**/*.jsonl"):
        try:
            st = jsonl.stat()
        except OSError:
            continue
        if st.st_mtime < cutoff or st.st_size == 0:
            continue
        if _is_noise_session(jsonl):
            continue
        if exclude_self and exclude_self in jsonl.stem:
            continue
        slug = jsonl.parent.name
        sessions.append({
            "label": claude_label(jsonl),
            "src": str(jsonl),
            "source": "claude",
            "size": st.st_size,
            "mtime": int(st.st_mtime),
            "centerpiece": args.centerpiece_repo in slug,
        })
    if CODEX_SESSIONS.exists():
        for jsonl in CODEX_SESSIONS.glob("**/*.jsonl"):
            try:
                st = jsonl.stat()
            except OSError:
                continue
            if st.st_mtime < cutoff or st.st_size == 0:
                continue
            if exclude_self and exclude_self in jsonl.stem:
                continue
            sessions.append({
                "label": codex_label(jsonl),
                "src": str(jsonl),
                "source": "codex",
                "size": st.st_size,
                "mtime": int(st.st_mtime),
                "centerpiece": False,
            })
    # de-dup labels, centerpieces first, then by size desc (big sessions = more signal)
    seen, uniq = set(), []
    for s in sorted(sessions, key=lambda s: (not s["centerpiece"], -s["size"])):
        if s["label"] in seen:
            continue
        seen.add(s["label"])
        uniq.append(s)

    wd = Path(args.workdir)
    wd.mkdir(parents=True, exist_ok=True)
    out = wd / "corpus-manifest.json"
    deliberate_exclusions = []
    if exclude_self:
        deliberate_exclusions.append({
            "session_stem": exclude_self,
            "reason": "weave lead self-session excluded for corpus integrity",
        })
    manifest = {"sessions": uniq, "deliberate_exclusions": deliberate_exclusions}
    out.write_text(json.dumps(manifest, indent=2))
    cp = sum(1 for s in uniq if s["centerpiece"])
    total_mb = sum(s["size"] for s in uniq) / 1048576
    print(f"DISCOVERED {len(uniq)} sessions in last {args.hours}h "
          f"({cp} centerpiece, {total_mb:.1f} MB total) -> {out}")
    for s in uniq[: args.show]:
        mark = "★" if s["centerpiece"] else " "
        print(f"  {mark} {s['label']:<40} {s['size']/1024:8.0f} KB  {s['source']}")
    if len(uniq) > args.show:
        print(f"  … +{len(uniq) - args.show} more (see {out})")
    return 0


def load_manifest(wd: Path) -> list[dict]:
    raw = json.loads((wd / "corpus-manifest.json").read_text())
    if isinstance(raw, list):
        return raw
    return raw.get("sessions", [])


def findings_path(wd: Path, label: str) -> Path:
    return wd / "findings" / (label.replace("/", "__") + ".jsonl")


def show_line(args) -> int:
    """Hold the requested evidence until EOF verifies the archive and digest."""
    sessions = [s for s in load_manifest(Path(args.workdir)) if s["label"] == args.label]
    if len(sessions) != 1:
        raise ValueError("unknown or ambiguous session label")
    if args.line is not None and args.line < 1:
        raise ValueError("line numbers start at 1")
    if args.find == "":
        raise ValueError("empty search text")
    needle = args.find.encode("utf-8") if args.find is not None else None
    selected = None
    # One bit per line keeps even a search matching every record bounded.
    hits = bytearray()
    for number, line in enumerate(primary_lines(sessions[0]), 1):
        if number == args.line:
            selected = line
        if needle is not None and needle in line:
            index, bit = divmod(number - 1, 8)
            hits.extend(bytes(index + 1 - len(hits)))
            hits[index] |= 1 << bit
    if selected is not None:
        sys.stdout.buffer.write(selected)
    for index, mask in enumerate(hits):
        if mask:
            for bit in range(8):
                if mask & (1 << bit):
                    print(index * 8 + bit + 1)
    return 0 if selected is not None or hits else 1


# ----------------------------------------------------------------- prepare ---
def prepare(args) -> int:
    wd = Path(args.workdir)
    sessions = load_manifest(wd)
    digests = wd / "digests"
    ctx = wd / "mine-context"
    digests.mkdir(parents=True, exist_ok=True)
    ctx.mkdir(parents=True, exist_ok=True)
    min_bytes = int(args.digest_min_mb * 1048576)
    for s in sessions:
        # The optional digest tool accepts plain JSONL only. Archived sessions
        # go directly through the streaming context reader.
        if ("ranges" not in s and s["source"] == "claude" and s["src"].endswith(".jsonl") and
                s["size"] >= min_bytes and SESSION_MINER.exists()):
            dg = digests / (s["label"].replace("/", "__") + ".md")
            if not dg.exists():
                r = subprocess.run(
                    [sys.executable, str(SESSION_MINER), "--src", s["src"],
                     "--out", str(dg), "--label", s["label"].split("/")[0]],
                    capture_output=True, text=True,
                )
                if r.returncode != 0:
                    print(f"  digest FAIL {s['label']}: {r.stderr.strip()[:200]}", file=sys.stderr)
                else:
                    s["digest"] = str(dg)
            else:
                s["digest"] = str(dg)
        # build the compact mine-context (digest + grep excerpts)
        r = subprocess.run(
            [sys.executable, str(PREP), "--ctx-dir", str(ctx)],
            input=json.dumps(s), capture_output=True, text=True,
        )
        if r.returncode != 0:
            print(f"  ctx FAIL {s['label']}: {r.stderr.strip()[:200]}", file=sys.stderr)
            return 1
        print(r.stdout.strip())
    # Range contexts have no separate digest. Keep the atomically published
    # inventory intact even if preparation is interrupted.
    if sessions and all("ranges" in s for s in sessions):
        print(f"prepared {len(sessions)} context files -> {ctx}")
        return 0
    # persist any digest paths we filled in (preserve deliberate_exclusions wrapper)
    manifest_path = wd / "corpus-manifest.json"
    raw = json.loads(manifest_path.read_text())
    if isinstance(raw, list):
        raw = {"sessions": sessions, "deliberate_exclusions": []}
    else:
        raw["sessions"] = sessions
    manifest_path.write_text(json.dumps(raw, indent=2))
    print(f"prepared {len(sessions)} context files -> {ctx}")
    return 0


# ------------------------------------------------------------------ batches ---
def batches(args) -> int:
    wd = Path(args.workdir)
    sessions = load_manifest(wd)
    need = [s for s in sessions if _complete_findings(wd, s["label"]) is None]
    size = args.size
    if not 8 <= size <= 12:
        raise ValueError("batch size must be 8..12")
    plan = [need[i:i + size] for i in range(0, len(need), size)]
    out = wd / "batch-manifest.json"
    out.write_text(json.dumps({
        "batch_size": size,
        "total_remaining": len(need),
        "batches": [
            {"batch_id": i + 1,
             "sessions": [{"label": s["label"], "source": s["source"],
                           **({"range_manifest": str(wd / "corpus-manifest.json")}
                              if "ranges" in s else {"src": s["src"]}),
                           "centerpiece": s["centerpiece"],
                           "ctx": str(wd / "mine-context" / (s["label"].replace("/", "__") + ".md")),
                           "out": str(findings_path(wd, s["label"]))}
                          for s in batch]}
            for i, batch in enumerate(plan)
        ],
    }, indent=2))
    print(f"wrote {out} — {len(need)} sessions in {len(plan)} batches of <= {size} (centerpieces first)")
    return 0


def _complete_findings(wd: Path, label: str) -> int | None:
    """An empty file is complete. Only missing or malformed output needs a retry."""
    fp = findings_path(wd, label)
    count = 0
    try:
        with fp.open(encoding="utf-8") as lines:
            for line in lines:
                if line.strip():
                    if not isinstance(json.loads(line), dict):
                        return None
                    count += 1
    except (FileNotFoundError, ValueError):
        return None
    return count


def status(args) -> int:
    wd = Path(args.workdir)
    sessions = load_manifest(wd)
    done, need = [], []
    for s in sessions:
        n = _complete_findings(wd, s["label"])
        if n is not None:
            done.append((s["label"], n, s["centerpiece"]))
        else:
            need.append((s["label"], s["centerpiece"]))
    print(f"sessions={len(sessions)} done={len(done)} need={len(need)}")
    for lab, n, cp in sorted(done):
        print(f"  OK   {'★' if cp else ' '} {lab} ({n} findings)")
    for lab, cp in sorted(need):
        print(f"  NEED {'★' if cp else ' '} {lab}")
    return 0 if not need else 1


def aggregate(args) -> int:
    wd = Path(args.workdir)
    if not (wd / "findings").is_dir():
        print("ERROR: findings directory missing", file=sys.stderr)
        return 1
    allowed = {findings_path(wd, s["label"]).name for s in load_manifest(wd)}
    build = runpy.run_path(str(LEDGER))["build"]
    return build(str(wd / "findings"), str(wd), args.title, args.tokens, args.strict, allowed)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("discover"); d.set_defaults(func=discover)
    d.add_argument("--domain-manifest", type=Path, help="exact domain-units.jsonl with adjacent coverage.json")
    d.add_argument("--t3-metadata", type=Path, help="v1 tracking export used for the domain census")
    d.add_argument("--t3", choices=["unavailable"], help="explicitly unmeasured T3 coverage (partition only)")
    d.add_argument("--partition", type=Path, help="clean/deferred/unmeasured ledger for the entire admitted set")
    d.add_argument("--partition-sha256", nargs="?", const="", metavar="HEX",
                   help="required with --partition, SHA-256 pinned by the selection lead")
    d.add_argument("--domain-config", type=Path, help="domain map used for the domain census")
    d.add_argument("--claude-root", type=Path, action="append",
                   help="confirm census Claude roots (legacy inventories default to ~/.claude/projects)")
    d.add_argument("--hours", type=float, default=24)
    d.add_argument("--workdir", required=True)
    d.add_argument("--centerpiece-repo", default="orchestrator")
    d.add_argument("--show", type=int, default=30)
    d.add_argument("--exclude-self", default=None,
                   help="session id (stem) of the weave's own live session, to keep it out of the corpus")

    pr = sub.add_parser("prepare"); pr.set_defaults(func=prepare)
    pr.add_argument("--workdir", required=True)
    pr.add_argument("--digest-min-mb", type=float, default=0.5)

    show = sub.add_parser("show-line", help="resolve a citation in plain or gzip JSONL")
    show.set_defaults(func=show_line)
    show.add_argument("--workdir", required=True)
    show.add_argument("--label", required=True)
    mode = show.add_mutually_exclusive_group(required=True)
    mode.add_argument("--line", type=int, help="print this 1-based line")
    mode.add_argument("--find", help="print only line numbers containing this literal text")

    b = sub.add_parser("batches"); b.set_defaults(func=batches)
    b.add_argument("--workdir", required=True)
    b.add_argument("--size", type=int, default=10)

    run = sub.add_parser("run", help="receipt-backed waves; worker JSON protocol in batch_runner.py")
    from batch_runner import execute
    run.set_defaults(func=execute)
    run.add_argument("--workdir", required=True)
    run.add_argument("--units", required=True, help="JSON array of objects with unique id")
    run.add_argument("--instructions", required=True, help="identical instructions for all units")
    run.add_argument("--size", type=int, default=10)
    run.add_argument("--usage", default="~/.config/tokenlayer/usage.json")
    run.add_argument("--pool", required=True, help="vendors key or claude:ACCOUNT_LABEL (id also accepted)")
    run.add_argument("--used-threshold", type=float, default=95)
    run.add_argument("--max-age", type=float, default=1800, help="maximum observation age in seconds")
    run.add_argument("--unit-timeout", type=float, default=1800, help="worker process-group timeout in seconds")
    run.add_argument("--resume", action="store_true")
    run.add_argument("--worker", nargs=argparse.REMAINDER, required=True)

    s = sub.add_parser("status"); s.set_defaults(func=status)
    s.add_argument("--workdir", required=True)

    a = sub.add_parser("aggregate"); a.set_defaults(func=aggregate)
    a.add_argument("--workdir", required=True)
    a.add_argument("--tokens", type=int, default=0)
    a.add_argument("--title", default="Weave Action-Ledger")
    a.add_argument("--strict", action="store_true")

    args = p.parse_args()
    try:
        return args.func(args)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"weave-run: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
