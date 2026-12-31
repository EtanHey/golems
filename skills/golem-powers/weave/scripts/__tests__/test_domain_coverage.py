"""Selection coverage through the CLI, including lost joins in both orders."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from env_redact import RedactedEnv

CLI = Path(__file__).resolve().parents[1] / "condense.py"
EARLY, NOW, LATE = ("2025-07-01T00:00:0%dZ" % n for n in range(3))
CUTOFF = "2025-07-01T00:00:01.000001Z"
ROOT = dict(provider="codex", session_id="source")
CHILD = dict(provider="codex", session_id="native")
LEAF = dict(provider="claude", session_id="leaf")
ACTIVE = dict(path="/sample", start=NOW)
TRACK = dict(ROOT, tracked=[ACTIVE])
DELEGATE = dict(LEAF, delegate_of=CHILD)
CONFIG = dict(schema_version=1, domain="sample", paths=["/sample"], tools={},
              commands={"build": ["sample", "build"]})


def codex(name, parent=None, **fields):
    source = {"subagent": {"thread_spawn": {"parent_thread_id": parent}}} if parent else "cli"
    return dict(type="session_meta", timestamp=NOW, payload=dict(id=name, source=source, **fields))


def claude(name, **fields):
    return dict(type="user", sessionId=name, timestamp=NOW, **fields)


FAMILY = [codex("source"), codex("native", "source"), claude("leaf")]
MEMBERS = ["leaf", "native", "source"]
LINKS = ["delegate native leaf", "native source native"]


def export(*rows, **fields):
    return dict(schema_version=1, as_of=CUTOFF, sessions=list(rows)) | fields


def cases():
    good = export(TRACK, DELEGATE)
    joined = dict(members=MEMBERS, links=LINKS, complete=True, unmatched=0, unresolved_edges=0)
    yield "joined", FAMILY, good, joined
    stray = dict(provider="codex", session_id="extra", tracked=[ACTIVE])
    more = export(TRACK, DELEGATE, stray)
    held = dict(joined, complete=False, unmatched=1, unexplained=1, future_only=0)
    yield "stray", FAMILY, more, held
    yield "repair", FAMILY + [codex("extra")], more, dict(joined, members=["extra", *MEMBERS])
    yield "direct orphan", FAMILY + [codex("orphan", "gone", cwd="/sample")], more, dict(
        held, members=sorted(MEMBERS + ["orphan"]), links=sorted(LINKS + ["native gone orphan"]), unresolved_edges=1)
    yield "missing export", FAMILY, None, dict(complete=False, unmatched=None)
    missing = dict(provider="codex", session_id="extra")
    yield "absent delegate parent", FAMILY, export(TRACK, dict(DELEGATE, delegate_of=missing)), dict(
        members=["native", "source"], complete=False, unresolved_edges=1,
        links=["delegate extra leaf", "native source native"], pending=["leaf"],
        unresolved_edge_reasons={"missing_parent": 1})
    yield "missing delegate child", FAMILY[:2], good, dict(
        members=["native", "source"], complete=False, unresolved_edges=1, unmatched=1, links=LINKS,
        unresolved_edge_reasons={"missing_child": 1})
    yield "both endpoints missing", FAMILY[:1], good, dict(
        members=["source"], complete=False, unresolved_edges=1, unmatched=1, links=LINKS[:1],
        unresolved_edge_reasons={"missing_both": 1})
    yield "conflicting parent", FAMILY, export(TRACK, dict(CHILD, delegate_of=LEAF)), dict(
        complete=False, members=["source"], unresolved_edges=2, pending=["native"],
        links=["delegate leaf native", "native source native"], unresolved_edge_reasons={"conflicting_parents": 2})
    # An omitted delegation and a genuinely unrelated unit give identical inputs.
    # A successful local join is insufficient evidence of export completeness.
    for name in ("omitted link", "unrelated control"):
        yield name, FAMILY, export(TRACK), dict(members=["native", "source"], unmatched=0,
                                               links=["native source native"], reconciliation_required=True)
    future = dict(codex("extra", cwd="/sample"), timestamp=LATE)
    yield "future only", FAMILY + [future], more, dict(held, future_only=1, unexplained=0)
    yield "future plus unknown", FAMILY + [[future, {"type": "user"}]], more, held
    yield "future plus undated copy", FAMILY + [future, dict(future, timestamp=None)], more, held
    yield "mixed identities", FAMILY + [[future, dict(codex("other"), timestamp=LATE)]], more, held
    yield "undated metadata", FAMILY + [dict(codex("extra"), timestamp=None)], more, held
    yield "unknown time without tracking", FAMILY + [dict(codex("extra"), timestamp=None)], good, dict(
        joined, complete=False, pending=["unknown"])
    yield "future hit ignored", FAMILY + [[codex("extra"), future]], good, joined
    for name, stamp in (("undated", None), ("invalid", "bad"), ("future", LATE)):
        yield name + " delegate", FAMILY[:2] + [dict(claude("leaf"), timestamp=stamp)], good, dict(
            complete=False, members=["native", "source"], unresolved_edges=1, links=LINKS, unmatched=1,
            future_only=int(stamp == LATE), unexplained=int(stamp != LATE))
    yield "end excluded", FAMILY, export(dict(ROOT, tracked=[dict(ACTIVE, start=EARLY, end=NOW)]),
                                          DELEGATE), dict(joined, members=[])
    yield "after cutoff", FAMILY, export(dict(ROOT, tracked=[dict(ACTIVE, start=LATE)]),
                                         DELEGATE), dict(joined, members=[])
    yield "absent fork source", FAMILY + [claude("fork", forkedFromId="gone")], good, dict(
        joined, missing_fork_sources=1, links=sorted(LINKS + ["fork gone fork"]), pending=[])
    forks = [claude(name, forkedFromId="gone") for name in ("first", "second")]
    yield "shared missing fork source", FAMILY + forks, good, dict(
        joined, missing_fork_sources=1, links=sorted(LINKS + ["fork gone first", "fork gone second"]))
    call = dict(type="response_item", timestamp=NOW, payload=dict(type="function_call", name="shell",
                arguments=json.dumps(dict(command="wrap sample build"))))
    branch = FAMILY[1:] + [claude("fork", forkedFromId="leaf"), codex("hit", "native", cwd="/sample")]
    yield "pending chain", [[FAMILY[0], call], *branch], export(DELEGATE), dict(
        complete=False, members=["hit"], pending=MEMBERS, inherited=["leaf", "native"])
    leaf = [FAMILY[2], dict(claude("leaf", cwd="/sample"), timestamp=None)]
    yield "pending chain with gapped leaf", [[FAMILY[0], call], FAMILY[1], leaf], export(DELEGATE), dict(
        complete=False, members=[], pending=MEMBERS, inherited=["leaf", "native"],
        gaps=[("leaf", ["ancestor_adjudicate", "undated_cwd", "undated_identity"]),
              ("native", ["ancestor_adjudicate"]), ("source", ["adjudicate"])])
    yield "resolved chain", [FAMILY[0], *branch], good, dict(
        complete=True, members=["hit", *MEMBERS], pending=[], inherited=[])
    cycle = dict(ROOT, delegate_of=LEAF)
    yield "pending cycle", [[FAMILY[0], call], *branch], export(DELEGATE, cycle), dict(
        complete=False, members=["hit"], pending=MEMBERS)
    yield "missing parent chain", FAMILY[1:], export(DELEGATE), dict(
        complete=False, unresolved_edges=1, pending=["leaf", "native"], inherited=["leaf"])
    invalid = {
        "duplicate": export(TRACK, TRACK),
        "wrong version": export(schema_version=2),
        "boolean version": export(schema_version=True),
        "stale": export(as_of=EARLY),
        "missing sessions": dict(schema_version=1, as_of=CUTOFF),
        "bad sessions": export(sessions={}),
        "invalid identity": export(dict(ROOT, session_id="")),
        "invalid agent": export(dict(ROOT, agent_id=[])),
        "invalid provider": export(dict(ROOT, provider="other")),
        "invalid delegate": export(dict(LEAF, delegate_of={})),
        "invalid tracked": export(dict(ROOT, tracked={})),
        "bad folder": export(dict(ROOT, tracked=[None])),
        "missing start": export(dict(ROOT, tracked=[dict(path="/sample")])),
        "unknown top": export(origin="unknown"),
        "unknown row": export(dict(TRACK, handoffs=[])),
        "unknown folder": export(dict(ROOT, tracked=[dict(ACTIVE, typo=1)])),
        "unknown parent": export(dict(LEAF, delegate_of=dict(ROOT, extra=True))),
        "incomplete": export(TRACK, DELEGATE, complete=False),
        "gaps": export(TRACK, DELEGATE, gaps=["gap"]),
        "self certified": export(stray, complete=True),
    }
    for name, fields in (("inverted", dict(end=EARLY)), ("empty", dict(end=NOW)),
                         ("bad start", dict(start="bad")), ("bad end", dict(end="")),
                         ("naive", dict(start=NOW[:-1])), ("relative", dict(path="relative"))):
        for row in (ROOT, stray):
            invalid[name + " " + row["session_id"]] = export(dict(row, tracked=[dict(ACTIVE, **fields)]))
    for name, metadata in invalid.items():
        yield name, FAMILY, metadata, dict(exit=1, coverage=False)


def select(inputs, rows, metadata, reverse, seed=None):
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder)
        out = home / "out"
        (home / "config").write_text(json.dumps(CONFIG))
        args = [sys.executable, CLI, "inventory-census", "--mac", "toy", "--output-dir", out,
                "--domain", "sample", "--domain-config", home / "config", "--as-of", CUTOFF]
        if metadata is not None:
            if reverse and isinstance(metadata.get("sessions"), list):
                metadata = dict(metadata, sessions=metadata["sessions"][::-1])
            (home / "export").write_text(json.dumps(metadata))
            args.extend(["--t3-metadata", home / "export"])
        names = {("codex", "gone"), ("codex", "extra"), ("codex", "source"), ("codex", "native"),
                 ("claude", "leaf"), ("claude", "gone")}
        roots = {"claude": [], "codex": []}
        for data in reversed(rows) if reverse else rows:
            records = data if isinstance(data, list) else [data]
            first = records[0]
            provider = "claude" if "sessionId" in first else "codex"
            name = first.get("sessionId") or first["payload"]["id"]
            names.add((provider, name))
            root = inputs / f"{provider}-{len(roots[provider])}"
            root.mkdir(exist_ok=True)
            roots[provider].append(str(root))
            (root / "unit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
            args.extend(["--" + provider + "-root", root])
        for provider in ("claude", "codex"):
            flag = "--" + provider + "-root"
            if flag not in args:
                root = inputs / provider
                root.mkdir(exist_ok=True)
                roots[provider].append(str(root))
                args.extend([flag, root])
        updates = {"HOME": folder}
        if seed is not None:
            updates["PYTHONHASHSEED"] = str(seed)
        env = RedactedEnv(dict(os.environ, **updates))
        run = subprocess.run(args, timeout=10, capture_output=True, env=env)
        receipt = out / "coverage.json"
        result = {"exit": run.returncode, "coverage": receipt.exists()}
        if not receipt.exists():
            return result

        def read(file):
            return [json.loads(line) for line in (out / file).read_text().splitlines()]

        raw = receipt.read_bytes()
        cov = json.loads(raw)
        assert set(cov) == {
            "schema_version", "as_of", "domain", "mac", "physical", "admitted", "excluded", "duplicates",
            "grown_during_scan", "parse_errors", "undated_rows", "open_tail", "uncertain_units", "outside_root",
            "missing_fork_sources", "unresolved_edges", "complete", "unresolved_edge_reasons",
            "reconciliation_required", "valid", "t3", "unmatched", "future_only", "unexplained",
            "decoders", "roots", "map_sha256", "sha256", "groups",
        }
        evidence = dict(config=CONFIG, mac="toy", roots=roots)
        expected_hash = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
        assert cov["mac"] == "toy" and cov["roots"] == roots
        assert cov["map_sha256"] == expected_hash
        assert cov["sha256"] == hashlib.sha256((out / "domain-units.jsonl").read_bytes()).hexdigest()
        if seed is not None:
            result["receipt_bytes"] = raw
        lookup = {hashlib.sha256(json.dumps([p, n, None]).encode()).hexdigest(): n for p, n in names}
        units, exclusions = read("domain-units.jsonl"), read("exclusions.jsonl")
        assert len(units) == cov["admitted"] and len(exclusions) == cov["excluded"]
        assert len(units) + len(exclusions) + cov["duplicates"] == len(rows) == cov["physical"]
        # Check the units digest above against each run's own paths and mtimes.
        result.update({k: v for k, v in cov.items() if k != "sha256"})
        result.update(members=sorted(lookup[u["unit_id"]] for u in units),
                      gaps=sorted((lookup.get(e["unit_id"], "unknown"), e["uncertainty"]) for e in exclusions),
                      links=sorted(f'{e["kind"]} {lookup[e["parent"]]} {lookup[e["child"]]}'
                                   for e in read("edges.jsonl")),
                      pending=sorted(lookup.get(e["unit_id"], "unknown") for e in exclusions
                                     if e["reason"] == "adjudicate"),
                      inherited=sorted(lookup.get(e["unit_id"], "unknown") for e in exclusions
                                       if "ancestor_adjudicate" in e["uncertainty"]))
        return result


class Coverage(unittest.TestCase):
    def test_coverage(self):
        for name, rows, metadata, expected in cases():
            with tempfile.TemporaryDirectory() as folder:
                forward, backward = (select(Path(folder).resolve(), rows, metadata, reverse)
                                     for reverse in (False, True))
            for reverse, actual in ((False, forward), (True, backward)):
                with self.subTest(case=name, reverse=reverse):
                    wanted = {"exit": 0, "coverage": True, **expected}
                    self.assertEqual({k: actual.get(k, "missing") for k in wanted}, wanted)
            with self.subTest(case=name):
                self.assertEqual(forward, backward)

    def test_receipt_bytes_across_hash_seeds_and_orders(self):
        # Roots are part of the receipt. Keep them fixed while reversing the inputs.
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        inputs = Path(folder.name).resolve()
        rows = FAMILY[:2] + [codex("orphan", "gone")]
        receipts = set()
        for seed in (0, 2):
            for reverse in (False, True):
                with self.subTest(seed=seed, reverse=reverse):
                    result = select(inputs, rows, export(CHILD, DELEGATE), reverse, seed)
                    self.assertEqual(result["exit"], 0)
                    self.assertEqual(result["admitted"], 0)
                    self.assertEqual(result["unresolved_edge_reasons"], {"missing_child": 1, "missing_parent": 1})
                    receipts.add(result["receipt_bytes"])
        self.assertEqual(len(receipts), 1)
