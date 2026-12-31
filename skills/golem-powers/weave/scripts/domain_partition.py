"""Partition admission after full census reconciliation.

The selection lead writes subset.json and supplies its SHA-256 independently.
Discovery verifies the pin against the exact bytes it parses, binding them to
what the lead reviewed. It trusts the lead's origin, closure, round trip, gate
zeros and view checks. It re-checks the family bound and propagates deferred
members across the family. Calls between admitted units must stay within
one ledger family. Each clean session's partition_digest binds all primary
ranges, including every fork, separately from any single-copy decoded_sha256.

Required fields are reading_authorized (true), status (exactly READY), cutoff
(the census instant), integer admitted, clean, deferred and unmeasured_inside,
and ledger (one row per admitted unit).
Rows carry unit (native unit_id), family, bucket (clean/deferred/unmeasured)
and why (reason codes, empty only for clean). Additional planning metadata
cannot grant admission. Discovery records the digest of the exact bytes read.

A family includes ledger links, census edges in either direction (including
forks and excluded intermediates), and resolved native calls. A blocked
family must be deferred in the input. Never silently change the signed counts.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from condense import DiskState, claude_parent, events, native_key, obj, string, unique_fields, utc
from domain_source import decoded_records


class PartitionStatusError(ValueError):
    """A status diagnostic safe to show outside the inventory check."""


def _ledger(document, admitted, graph):
    status = document.get("status")
    if status != "READY":
        if "status" not in document:
            label = "missing"
        elif isinstance(status, str):
            label = ascii(status[:64])
        else:
            label = "null" if status is None else type(status).__name__
        raise PartitionStatusError(f"partition status must be READY, got {label}")
    if document["reading_authorized"] is not True:
        raise ValueError("partition reading not authorized")
    rows = document["ledger"]
    if not isinstance(rows, list):
        raise ValueError("invalid partition ledger")
    families, clean, representatives = {}, set(), {}
    counts = Counter()
    for row in rows:
        key, family, bucket, why = row["unit"], row["family"], row["bucket"], row["why"]
        if (key not in admitted or key in families or not string(family) or not family.strip()
                or bucket not in ("clean", "deferred", "unmeasured")
                or not isinstance(why, list) or bool(why) != (bucket != "clean")
                or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", code) for code in why)):
            raise ValueError("invalid partition row")
        if any(row[k] != admitted[key][k] for k in ("provider", "kind", "month") if k in row):
            raise ValueError("partition identity mismatch")
        families[key] = family
        _join(graph, key, representatives.setdefault(family, key))
        counts[bucket] += 1
        if bucket == "clean":
            clean.add(key)
    expected = dict(admitted=len(admitted), clean=counts["clean"], deferred=counts["deferred"],
                    unmeasured_inside=counts["unmeasured"])
    if families.keys() != admitted.keys() or any(type(document[k]) is not int or document[k] != n
                                                 for k, n in expected.items()):
        raise ValueError("unbalanced partition")
    return clean, expected, families


def _join(graph, a, b):
    graph[a].add(b)
    graph[b].add(a)


# Only structured tool calls and their own returns constitute evidence.
# Task handles, names in prose and a caller's asserted bound are insufficient.
_NON_FAMILY = {
    "claude": {"TaskCreate", "TaskUpdate", "TaskList", "TaskGet", "TaskOutput", "TaskStop",
               "ListAgents", "mcp__t3-code__send_to_user", "mcp__t3-code__task_status", "mcp__exa__agent_run"},
    "codex": {"mcp__t3-code__send_to_user", "wait_agent", "close_agent"},
}
_FAMILY_TOOL = re.compile(r"launch|spawn|delegate|handoff|transfer|create_?threads|workflow|agent|task|send", re.I)
_TARGETS = ("agent_id", "agentId", "childThreadId", "child_thread_id", "threadId", "thread_id",
            "sessionId", "session_id", "child_session_id", "childSessionId", "newThreadId")


def _family_tool(harness, name):
    if name in _NON_FAMILY.get(harness, ()):
        return False
    # A version or routing suffix can follow the part that starts a session.
    return bool(_FAMILY_TOOL.search(name or ""))


def _targets(body, details):
    if details.get("is_error") or details.get("isError"):
        return set()
    try:
        value = json.loads(body, object_pairs_hook=unique_fields)
    except ValueError:
        value = {}
    targets = set()
    for result in (details, obj(value), obj(obj(value).get("structuredContent"))):
        if result.get("isError") or result.get("error"):
            return set()
        for field in _TARGETS:
            if ident := string(result.get(field)):
                targets.add(ident)
    return targets


def partition_digest(plan):
    """Bind the complete ordered range evidence, including equal-start siblings."""
    ranges = [
        dict(primary=r["primary"], start=r["start"], end=r["end"],
             decoded_sha256=plan["decoded"][r["primary"]]["sha256"])
        for r in sorted(plan["ranges"], key=lambda r: (r["start"], r["primary"]))
    ]
    return hashlib.sha256(json.dumps(ranges, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _branches(unit, admitted):
    if admitted:
        plan = unit["plan"]
        # A continuing primary carries its whole ancestry. Replay each distinct
        # path independently so a sibling's result cannot resolve its call.
        copies = {c["source_id"]: c for c in unit["copies"]}
        for sid in dict.fromkeys(r["primary"] for r in plan["ranges"]):
            yield dict(copies[sid], decoded_sha256=plan["decoded"][sid]["sha256"])
    else:
        # Exclusions have no published ranges. Check every physical path.
        for copy in unit["copies"]:
            yield dict(copy, decoded_sha256=unit["fingerprints"][copy["source_id"]])


def _native(key, provider, copy, cutoff, state):
    """Index identifiers on one verified branch. Resolve after all sessions are known."""
    state.reset()
    sessions, agents, parents, future = set(), set(), set(), set()
    future_agents = set()
    calls, family_calls, results = Counter(), set(), defaultdict(list)
    bad = in_window = undated = False
    for line, _ in decoded_records(copy, allow_empty=provider is None):
        row = json.loads(line, object_pairs_hook=unique_fields)
        typ = row.get("type")
        payload = obj(row.get("payload")) if typ in ("session_meta", "turn_context") else {}
        stamp = row.get("timestamp") or payload.get("timestamp")
        sid = (string(payload.get("id")) or string(payload.get("session_id")) if typ == "session_meta"
               else string(row.get("sessionId")) or string(row.get("session_id")))
        if not stamp:
            undated = True
        elif utc(stamp) >= cutoff:
            if sid:
                future.add(sid)
            if agent := string(row.get("agentId")):
                future_agents.add(agent)
            continue
        else:
            in_window = True
        if sid:
            sessions.add(sid)
        if agent := string(row.get("agentId")):
            agents.add(agent)
        for record in (row, payload):
            for field in ("parentSessionId", "parent_session_id", "forkedFromId"):
                if parent := string(record.get(field)):
                    parents.add(parent)
        spawn = obj(obj(obj(payload.get("source")).get("subagent")).get("thread_spawn"))
        if spawn:
            if parent := string(spawn.get("parent_thread_id")):
                parents.add(parent)
            else:
                bad = True
        # Exclusions lack a provider. Record type distinguishes the two native
        # formats even when the identity record comes after the call.
        harness = provider or ("codex" if typ in ("response_item", "session_meta", "event_msg") else "claude")
        for kind, name, body, details, ident in events(row, harness, state):
            if kind == "tool_call":
                if string(ident):
                    calls[ident] += 1
                if _family_tool(harness, name):
                    if not stamp or not string(ident):
                        bad = True
                    else:
                        family_calls.add(ident)
            elif kind == "tool_result" and ident in family_calls:
                results[ident].append(_targets(body, details) if stamp else set())
    # An excluded future-only copy can certify an outside target only from
    # decoded timestamps and a unique identity. No ledger boolean can do so.
    if not in_window and not undated and len(future) == 1 and provider is None:
        sid, = future
        if key in (native_key("codex", sid), native_key("claude", sid)):
            return future, [], False
        if len(future_agents) == 1 and key == native_key("claude", sid, next(iter(future_agents))):
            return future_agents, [], False
    aliases = set()
    if len(sessions) == 1:
        sid, = sessions
        if native_key("codex", sid) == key or native_key("claude", sid) == key:
            aliases.add(sid)
        elif len(agents) == 1 and native_key("claude", sid, next(iter(agents))) == key:
            aliases.update(agents)
            if not parents and (parent := claude_parent(Path(copy["src"]))):
                parents.add(parent.stem)
            if not parents:
                bad = True
    if not aliases:
        bad = True
    targets = [({parent}, False) for parent in parents]
    for ident in family_calls:
        if calls[ident] != 1 or len(results[ident]) != 1 or not results[ident][0]:
            bad = True
        else:
            targets.append((results[ident][0], True))
    return aliases, targets, bad


def validate_partition(document, admitted, excluded, edges, cutoff):
    graph = defaultdict(set)
    clean, counts, families = _ledger(document, admitted, graph)
    for edge in edges:
        _join(graph, edge["child"], edge["parent"])

    aliases, references = defaultdict(set), {}
    blocked = admitted.keys() - clean
    state = DiskState(":memory:")
    with closing(state.db):
        for unit in [*admitted.values(), *excluded]:
            key = unit["unit_id"]
            references[key] = []
            provider = unit["provider"] if key in admitted else None
            for copy in _branches(unit, key in admitted):
                names, targets, bad = _native(key, provider, copy, cutoff, state)
                references[key].extend(targets)
                if bad:
                    blocked.add(key)
                for name in names:
                    aliases[name].add(key)
            if key in clean:
                unit["partition_digest"] = partition_digest(unit["plan"])

    for key, calls in references.items():
        for names, is_call in calls:
            matches = set().union(*(aliases[name] for name in names))
            if len(matches) != 1 or key in matches or any(not aliases[name] for name in names):
                blocked.add(key)
            for target in matches:
                # Certified outside targets have no ledger row.
                if is_call and key in families and target in families and families[key] != families[target]:
                    blocked.add(key)
                _join(graph, key, target)

    pending = list(blocked)
    while pending:
        key = pending.pop()
        for other in graph[key] - blocked:
            blocked.add(other)
            pending.append(other)
    if clean & blocked:
        raise ValueError("partition includes an unbounded or deferred family")
    return clean, counts
