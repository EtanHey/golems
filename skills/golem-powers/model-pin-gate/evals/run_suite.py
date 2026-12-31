#!/usr/bin/env python3
"""Offline PreToolUse hook suite for model-pin-gate.

Feeds every RED/GREEN fixture to the hook wrapper on stdin and asserts the
Claude Code stdout schema:
  allow: {}
  block: {"decision":"block","reason":"..."}
  advisory: {"systemMessage":"..."}

The suite is local-only and bounded by a short per-case timeout.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
HOOK = Path(os.environ.get("MODEL_PIN_GATE_HOOK", ROOT / "scripts" / "model-pin-gate-hook.mjs"))
def real_node() -> str:
    """The binary behind the PATH node. A version-manager shim there can spend seconds setting up
    each fresh HOME the T3 cases create, longer than the per-case timeout."""
    found = shutil.which("node") or "node"
    try:
        path = subprocess.run([found, "-p", "process.execPath"], text=True, capture_output=True, timeout=30, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return found
    return path if path and os.access(path, os.X_OK) else found


NODE = os.environ.get("MODEL_PIN_GATE_NODE") or real_node()
TIMEOUT_SECONDS = float(os.environ.get("MODEL_PIN_GATE_TIMEOUT_SECONDS", "0.5"))


def load_cases() -> list[tuple[str, Path, dict]]:
    cases: list[tuple[str, Path, dict]] = []
    for group in ("green", "red"):
        for path in sorted((FIXTURES / group).glob("*.json")):
            cases.append((group, path, json.loads(path.read_text())))
    return cases


def child_env(**extra: str) -> dict[str, str]:
    """A small explicit environment for the hook, never the whole parent one."""
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""), "T3CODE_THREAD_ID": ""}
    env.update(extra)
    return env


def run_hook(fixture: dict) -> tuple[bool, str]:
    payload = fixture["payload"]
    env = child_env()
    cwd = None
    if "context" in fixture:
        temporary_home = tempfile.TemporaryDirectory(prefix="modelpin-t3-")
        home = Path(temporary_home.name)
        apex = home / "Gits/skill-creator"
        worker = home / ".t3/worktrees/skill-creator/worker"
        (apex / ".git").mkdir(parents=True)
        worker.mkdir(parents=True)
        payload = json.loads(json.dumps(payload).replace("@APEX_ROOT@", str(apex)).replace("@WORKTREE_ROOT@", str(worker)))
        env.update(HOME=str(home), T3CODE_THREAD_ID=fixture["context"]["threadId"])
        cwd = payload["cwd"]
    try:
        started = time.perf_counter()
        proc = subprocess.run(
            [NODE, str(HOOK)],
            input=json.dumps(payload),
            env=env, cwd=cwd,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000
    except subprocess.TimeoutExpired:
        return False, f"hook timed out after {TIMEOUT_SECONDS}s"
    except FileNotFoundError:
        return False, f"node executable not found: {NODE}"
    latency_budget = fixture.get("assert_latency_under_ms")
    if latency_budget is not None and elapsed_ms >= float(latency_budget):
        return False, f"hook took {elapsed_ms:.2f}ms, expected <{latency_budget}ms"
    if proc.returncode != 0:
        return False, f"hook exited {proc.returncode}: stderr={proc.stderr.strip()!r}"
    try:
        parsed = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        return False, f"stdout is not JSON: {exc}: {proc.stdout!r}"

    expect = fixture.get("expect")
    if expect == "PASS":
        if parsed == {}:
            return True, "allow"
        return False, f"expected allow {{}}, got {parsed!r}"
    if expect == "FLAG":
        if parsed.get("decision") != "block":
            return False, f"expected block decision, got {parsed!r}"
        reason = parsed.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            return False, f"block reason missing: {parsed!r}"
        violation = fixture.get("violation")
        if violation and violation not in reason:
            return False, f"reason missing {violation}: {reason!r}"
        if fixture.get("action_contains") and fixture["action_contains"] not in reason:
            return False, "missing sanctioned delegate_task path"
        lowered = reason.lower()
        for bad in (" never ", " don't ", " do not "):
            if bad in f" {lowered} ":
                return False, f"reason uses negative framing {bad.strip()!r}: {reason!r}"
        if '"model": "<model>"' not in reason and violation == "MODELPIN_AGENT_UNPINNED":
            return False, f"reason missing pin fix: {reason!r}"
        return True, "block"
    if expect == "ADVISORY":
        message = parsed.get("systemMessage")
        if not isinstance(message, str) or not message.strip():
            return False, f"expected systemMessage advisory, got {parsed!r}"
        violation = fixture.get("violation")
        if violation and violation not in message:
            return False, f"advisory missing {violation}: {message!r}"
        if parsed.get("decision") == "block":
            return False, f"advisory case must not block: {parsed!r}"
        return True, "advisory"
    return False, f"unknown expect={expect!r}"


def verify_fail_open() -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            [NODE, str(HOOK)],
            input="{not json",
            env=child_env(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"malformed stdin hook timed out after {TIMEOUT_SECONDS}s"
    except FileNotFoundError:
        return False, f"node executable not found: {NODE}"
    if proc.returncode != 0:
        return False, f"malformed stdin exited {proc.returncode}"
    try:
        parsed = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        return False, f"malformed stdin stdout not JSON: {exc}: {proc.stdout!r}"
    if parsed.get("decision") == "block" or "could not run" not in parsed.get("systemMessage", ""):
        return False, f"malformed stdin should allow with a failure advisory, got {parsed!r}"
    return True, "allow with advisory"


def verify_transcript_path_tail() -> tuple[bool, str]:
    for order in (("alpha", "beta"), ("beta", "alpha")):
        ok, detail = _verify_tail_order(order)
        if not ok:
            return False, detail
    return True, "last assistant in both orders"


def _verify_tail_order(order: tuple[str, str]) -> tuple[bool, str]:
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as tmp:
        path = Path(tmp.name)
        for model in order:
            line = {"type": "assistant", "message": {"role": "assistant", "model": model, "content": []}}
            tmp.write(json.dumps(line) + "\n")
    try:
        proc = subprocess.run(
            [NODE, str(HOOK)],
            input=json.dumps(
                {
                    "hook_event_name": "PreToolUse",
                    "transcript_path": str(path),
                    "tool_name": "Agent",
                    "tool_input": {"prompt": "missing model"},
                }
            ),
            env=child_env(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"transcript_path hook timed out after {TIMEOUT_SECONDS}s"
    except FileNotFoundError:
        return False, f"node executable not found: {NODE}"
    finally:
        path.unlink(missing_ok=True)

    if proc.returncode != 0:
        return False, f"transcript_path exited {proc.returncode}: stderr={proc.stderr.strip()!r}"
    try:
        parsed = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        return False, f"transcript_path stdout not JSON: {exc}: {proc.stdout!r}"
    reason = parsed.get("reason", "")
    if parsed.get("decision") != "block" or "MODELPIN_AGENT_UNPINNED" not in reason:
        return False, f"expected transcript_path block, got {parsed!r}"
    if f"seat model {order[-1]} has no tool_input.model" not in reason or parsed.get("systemMessage"):
        return False, f"expected the last assistant without a read advisory, got {parsed!r}"
    return True, "block"


def verify_dispatch_check() -> tuple[bool, str]:
    """The dispatch check's core verdicts; dispatch-check.test.mjs has the full table."""
    codex = {"providerInstanceId": "codex-worker", "model": "gpt-6.3-astra", "options": {"serviceTier": "default", "reasoningEffort": "medium"}}
    claude = {"providerInstanceId": "claudeAgent", "model": "claude-opus-5-6", "options": {"effort": "medium"}}
    missing = "Read and follow /nonexistent-dispatch-check/brief.md. "
    cases = (
        ("elevated", {**codex, "options": {"serviceTier": "priority"}}, "", 'serviceTier: "default"'),
        ("fast", {**claude, "options": {"fastMode": True}}, "", "fastMode: false"),
        ("no tier", {**codex, "options": {}}, "", 'serviceTier: "default"'),
        ("missing brief", claude, missing, "/nonexistent-dispatch-check/brief.md"),
        ("codex default", codex, "", None),
        ("claude effort only", claude, "", None),
        ("other Mac", {**claude, "environmentId": "other-mac"}, missing, None),
    )
    for name, target, task, refusal in cases:
        payload = {"tool_name": "mcp__t3-code__delegate_task", "tool_input": {
            "title": "skillcreator-w93", "task": task + "Report to /collab.md.", "target": target}}
        try:
            proc = subprocess.run([NODE, str(HOOK)], input=json.dumps(payload), text=True, capture_output=True,
                                  env=child_env(), timeout=TIMEOUT_SECONDS, check=False)
            parsed = json.loads(proc.stdout)
        except (subprocess.TimeoutExpired, FileNotFoundError, json.JSONDecodeError) as exc:
            return False, f"{name}: {exc}"
        if refusal is None and parsed != {}:
            return False, f"{name}: expected allow {{}}, got {parsed!r}"
        if refusal and (parsed.get("decision") != "block" or refusal not in parsed.get("reason", "")):
            return False, f"{name}: expected a refusal naming {refusal!r}, got {parsed!r}"
    return True, f"{len(cases)} cases"


def verify_measure_first() -> tuple[bool, str]:
    """A speed or defect brief names its Step 0 and Equal output lines; dispatch-check.test.mjs has the full table."""
    claude = {"providerInstanceId": "claudeAgent", "model": "claude-opus-5-6", "options": {"effort": "medium"}}
    step, equal = "Step 0: profile each stage first.", "Equal output: diff old and new output."
    with tempfile.TemporaryDirectory(prefix="measure-first-") as tmp:
        def brief(name: str, *lines: str) -> str:
            path = Path(tmp) / name
            path.write_text("\n".join(("# Work", *lines, "Report to /collab.md.")) + "\n")
            return str(path)
        cases = (
            ("speed, no lines", brief("a.md", "Kind: speed"), "implementation", "block", "Step 0:"),
            ("defect, placeholder", brief("b.md", "Kind: defect", step, "Equal output: TBD"), "implementation", "block", "Equal output:"),
            ("speed, both lines", brief("c.md", "Kind: speed", step, equal), "implementation", "allow", None),
            ("other", brief("d.md", "Kind: other"), "implementation", "allow", None),
            ("no kind", brief("e.md"), "implementation", "note", "Kind: line"),
            ("no kind, no role", brief("f.md"), None, "allow", None),
            ("review", brief("g.md", "Kind: speed"), "review", "allow", None),
        )
        for name, path, role, verdict, part in cases:
            tool_input = {"title": "skillcreator-w93", "task": f"Read and follow {path}", "target": claude}
            if role:
                tool_input["role"] = role
            payload = {"tool_name": "mcp__t3-code__delegate_task", "tool_input": tool_input}
            try:
                proc = subprocess.run([NODE, str(HOOK)], input=json.dumps(payload), text=True, capture_output=True,
                                      env=child_env(), timeout=TIMEOUT_SECONDS, check=False)
                parsed = json.loads(proc.stdout)
            except (subprocess.TimeoutExpired, FileNotFoundError, json.JSONDecodeError) as exc:
                return False, f"{name}: {exc}"
            got = "block" if parsed.get("decision") == "block" else "note" if "hookSpecificOutput" in parsed else "allow" if parsed == {} else "other"
            text = parsed.get("reason", "") + json.dumps(parsed.get("hookSpecificOutput", {}))
            if got != verdict or (part and part not in text):
                return False, f"{name}: expected {verdict} naming {part!r}, got {parsed!r}"
    return True, f"{len(cases)} cases"


# Seats whose model the transcript shows, plus one whose model cannot be read.
SEATS = {
    "opus seat": [{"type": "assistant", "message": {"model": "claude-opus-5-5"}}],
    "sonnet seat": [{"type": "assistant", "message": {"model": "claude-sonnet-5-5"}}],
    "fable seat": [{"type": "assistant", "message": {"model": "claude-fable-5-2"}}],
    "unreadable seat": None,
}
FABLE_SEAT = {"transcript": SEATS["fable seat"]}
MISSING_TRANSCRIPT = {"transcript_path": "/nonexistent-model-pin-gate/transcript.jsonl"}
# Valid JSONL whose newest event has a role that cannot be turned into text.
UNDECODABLE_EVENT = {"role": {"toString": "unreadable"}}
REPORT = "Report to /collab.md, not to the lead thread."
CLAUDE_TARGET = {"providerInstanceId": "claudeAgent", "model": "claude-opus-5-5", "options": {"effort": "medium"}}
CODEX_TARGET = {"providerInstanceId": "codex-worker", "model": "gpt-6.3-astra",
                "options": {"reasoningEffort": "medium", "serviceTier": "default"}}


def without(target: dict, field: str) -> dict:
    out = json.loads(json.dumps(target))
    if field == "effort":
        out["options"] = {k: v for k, v in out["options"].items() if k not in ("effort", "reasoningEffort")}
    else:
        out.pop(field, None)
    return out


def spawn(tool: str, target) -> tuple[str, dict]:
    """The same pin in each tool's own field."""
    if tool == "Agent":
        model = target.get("model") if isinstance(target, dict) else None
        return "Agent", {"prompt": "survey the repo", **({"model": model} if model else {})}
    if tool == "delegate_task":
        return "mcp__t3-code__delegate_task", {"title": "skills-w1 build", "task": f"Count files. {REPORT}", "target": target}
    if tool == "t3_thread_launch":
        sel = target if not isinstance(target, dict) else {
            k2: target[k1] for k1, k2 in (("providerInstanceId", "instanceId"), ("model", "model"), ("options", "options")) if k1 in target}
        return "mcp__t3_code__t3_thread_launch", {"title": "skills-w1 build", "message": f"Count files. {REPORT}", "modelSelection": sel}
    return "mcp__t3-code__create_threads", {"threads": [{"title": "skills-w1 build", "prompt": REPORT, "target": target}]}


def spawn_cases(unread: dict[str, dict]) -> list[tuple[str, str, dict, str | None]]:
    """(name, tool_name, payload extras, expected refusal text or None for allow)."""
    cases = []
    for seat, transcript in SEATS.items():
        extra = {"transcript": transcript} if transcript else {}
        for tool in ("Agent", "delegate_task", "t3_thread_launch", "create_threads"):
            pinned = CODEX_TARGET if tool == "create_threads" else CLAUDE_TARGET
            name, tool_input = spawn(tool, pinned)
            cases.append((f"{seat} {tool} pinned", name, {**extra, "tool_input": tool_input}, None))
            code = "MODELPIN_AGENT_UNPINNED" if tool == "Agent" else "MODELPIN_SPAWN_UNPINNED"
            name, tool_input = spawn(tool, without(pinned, "model"))
            cases.append((f"{seat} {tool} no model", name, {**extra, "tool_input": tool_input}, code))
            if tool != "Agent":
                name, tool_input = spawn(tool, without(pinned, "effort"))
                cases.append((f"{seat} {tool} no effort", name, {**extra, "tool_input": tool_input}, "options.<effort option>"))
                name, tool_input = spawn(tool, without(pinned, "providerInstanceId"))
                cases.append((f"{seat} {tool} no provider", name, {**extra, "tool_input": tool_input}, '"<provider instance>"'))
    mixed = {"threads": [{"title": "pinned one", "target": CODEX_TARGET}, {"title": "loose one", "target": {"model": "gpt-6.3-astra"}}]}
    cases.append(("create_threads one pinned, one not", "mcp__t3_code__create_threads", {"tool_input": mixed}, 'thread 1 ("loose one")'))
    for bad in ("claudeAgent", None, []):
        name, tool_input = spawn("delegate_task", bad)
        cases.append((f"delegate_task unreadable target {bad!r}", name, {"tool_input": tool_input}, "MODELPIN_SPAWN_UNPINNED"))
    name, tool_input = spawn("delegate_task", "{broken")
    cases.append(("delegate_task target as broken JSON text", name, {"tool_input": tool_input}, "MODELPIN_SPAWN_UNPINNED"))
    name, tool_input = spawn("delegate_task", json.dumps(CLAUDE_TARGET))
    cases.append(("delegate_task target as JSON text, pinned", name, {"tool_input": tool_input}, None))
    legacy = {"title": "skills-w1", "message": REPORT, "modelSelection": {"provider": "claudeAgent", "model": "claude-opus-5-5", "options": {"effort": "low"}}}
    cases.append(("t3_thread_launch legacy modelSelection.provider", "mcp__t3-code__t3_thread_launch", {"tool_input": legacy}, None))
    # Only the tool's own `model` field pins an Agent/Task call; an alias still feeds the Fable rules.
    for tool in ("Agent", "Task"):
        cases.append((f"{tool} with only modelName", tool, {"tool_input": {"modelName": "sonnet", "prompt": "x"}}, "MODELPIN_AGENT_UNPINNED"))
    cases.append(("Agent Fable alias below the apex", "Agent",
                  {"seat_id": "skillcreatorWorker", "tool_input": {"modelName": "claude-fable-5", "prompt": "x"}}, "MODELPIN_FABLE_BELOW_APEX"))
    # A target sent as JSON text gets the object's answer from the Fable rules too.
    fable_text = json.dumps({**CLAUDE_TARGET, "model": "claude-fable-5-2"})
    name, tool_input = spawn("delegate_task", fable_text)
    cases.append(("Fable target as JSON text below the apex", name, {"transcript": SEATS["opus seat"], "tool_input": tool_input}, "MODELPIN_FABLE_BELOW_APEX"))
    # What the gate refused before for a text target from a Fable seat stays refused.
    for label, target in (("Claude", CLAUDE_TARGET), ("Codex", CODEX_TARGET)):
        name, tool_input = spawn("delegate_task", json.dumps(target))
        cases.append((f"Fable seat, pinned {label} target as JSON text", name, {**FABLE_SEAT, "tool_input": tool_input}, "MODELPIN_DELEGATE_UNPINNED"))
    for tool in ("t3_thread_launch", "create_threads"):
        pinned = CODEX_TARGET if tool == "create_threads" else CLAUDE_TARGET
        name, tool_input = spawn(tool, pinned)
        key = "modelSelection" if tool == "t3_thread_launch" else None
        if key:
            tool_input[key] = json.dumps(tool_input[key])
        else:
            tool_input["threads"][0]["target"] = json.dumps(tool_input["threads"][0]["target"])
        cases.append((f"{tool} pinned, sent as JSON text", name, {"tool_input": tool_input}, None))
    # A transcript that cannot be read hides only the seat: every seat-independent rule still refuses.
    for tool in ("Agent", "Task", "delegate_task", "t3_thread_launch", "create_threads"):
        if tool == "Task":
            name, tool_input = "Task", {"prompt": "x"}
        else:
            name, tool_input = spawn(tool, {} if tool != "Agent" else {"prompt": "x"})
        code = "MODELPIN_AGENT_UNPINNED" if tool in ("Agent", "Task") else "MODELPIN_SPAWN_UNPINNED"
        for how, transcript in unread.items():
            cases.append((f"{tool} unpinned, transcript {how}", name, {**transcript, "tool_input": tool_input},
                          (code, "could not run its Fable-seat rules")))
    name, tool_input = spawn("delegate_task", {**CLAUDE_TARGET, "options": "effort=medium"})
    cases.append(("delegate_task unreadable options", name, {"tool_input": tool_input}, "options.<effort option>"))
    name, tool_input = spawn("t3_thread_launch", "claudeAgent")
    cases.append(("t3_thread_launch unreadable modelSelection", name, {"tool_input": tool_input}, "modelSelection.instanceId"))
    # Calls in the shape the routing docs show must keep passing.
    docs = [
        ("doc: Codex worker", CODEX_TARGET),
        ("doc: Grok Build, end-of-week burn",{"providerInstanceId": "cursor", "model": "grok-4.7", "options": {"fastMode": False, "reasoning_effort": "high"}}),
        ("doc: other Mac", {**CLAUDE_TARGET, "environmentId": "env-other-mac"}),
        ("doc: Antigravity thought level", {"providerInstanceId": "antigravity", "model": "gemini-4-neon", "options": {"thought_level": "high"}}),
        ("model listed with no effort option", {"providerInstanceId": "antigravity", "model": "gemini-pro-orchestrator-neon", "options": {}}),
        ("inherited options form", {**CLAUDE_TARGET, "options": [{"id": "effort", "value": "high"}, {"id": "fastMode", "value": False}]}),
    ]
    for label, target in docs:
        name, tool_input = spawn("delegate_task", target)
        cases.append((label, name, {"tool_input": tool_input}, None))
    launch = {"title": "skills-w1 other Mac", "message": REPORT, "environmentId": "env-other-mac", "projectId": "project-1",
              "workspaceStrategy": {"type": "worktree", "baseRef": "origin/master"},
              "modelSelection": {"instanceId": "codex-worker", "model": "gpt-6.3-astra",
                                 "options": {"reasoningEffort": "medium", "serviceTier": "default"}}}
    cases.append(("doc: code writes on the other Mac", "mcp__t3-code__t3_thread_launch", {"tool_input": launch}, None))
    cases.append(("follow-up message is not a spawn", "mcp__t3-code__t3_thread_send", {"tool_input": {"threadId": "t", "message": "next"}}, None))
    cases.append(("create_threads without a threads list fails open", "mcp__t3-code__create_threads", {"tool_input": {"threads": "x"}}, None))
    return cases


def verify_spawn_pins() -> tuple[bool, str]:
    """Every seat, every spawn tool: unpinned model or effort refused, pinned allowed."""
    with tempfile.TemporaryDirectory(prefix="modelpin-seat-") as tmp:
        odd = Path(tmp) / "transcript.jsonl"
        odd.write_text(json.dumps(UNDECODABLE_EVENT) + "\n")
        return check_spawn_pins({
            "missing": MISSING_TRANSCRIPT,
            "undecodable": {"transcript_path": str(odd)},
            "undecodable inline": {"transcript": [UNDECODABLE_EVENT]},
        })


def check_spawn_pins(unread: dict[str, dict]) -> tuple[bool, str]:
    cases = spawn_cases(unread)
    failed = []
    for name, tool_name, extra, refusal in cases:
        payload = {"hook_event_name": "PreToolUse", "tool_name": tool_name, **extra}
        try:
            proc = subprocess.run([NODE, str(HOOK)], input=json.dumps(payload), text=True, capture_output=True,
                                  env=child_env(), timeout=TIMEOUT_SECONDS, check=False)
            parsed = json.loads(proc.stdout)
        except (subprocess.TimeoutExpired, FileNotFoundError, json.JSONDecodeError) as exc:
            failed.append(f"{name}: {exc}")
            continue
        parts = refusal if isinstance(refusal, tuple) else (refusal,)
        if refusal is None and (parsed.get("decision") == "block" or "systemMessage" in parsed):
            failed.append(f"{name}: expected allow, got {parsed!r}")
        elif refusal and (parsed.get("decision") != "block" or any(p not in parsed.get("reason", "") for p in parts)):
            failed.append(f"{name}: expected a refusal naming {refusal!r}")
        elif refusal and any(s in parsed.get("reason", "") for s in ("model:'", "when Etan asked for it")) \
                and refusal != "MODELPIN_FABLE_BELOW_APEX":
            failed.append(f"{name}: the refusal suggests a model")
    # A pinned call whose transcript cannot be read is allowed, with the advisory.
    for how, transcript in unread.items():
        label = f"pinned Agent, transcript {how}"
        cases.append((label, "Agent", {}, None))
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Agent", **transcript, "tool_input": {"model": "sonnet", "prompt": "x"}}
        try:
            proc = subprocess.run([NODE, str(HOOK)], input=json.dumps(payload), text=True, capture_output=True,
                                  env=child_env(), timeout=TIMEOUT_SECONDS, check=False)
            parsed = json.loads(proc.stdout)
            if parsed.get("decision") == "block" or "could not run its Fable-seat rules" not in parsed.get("systemMessage", ""):
                failed.append(f"{label}: expected allow with advisory, got {parsed!r}")
        except (subprocess.TimeoutExpired, FileNotFoundError, json.JSONDecodeError) as exc:
            failed.append(f"{label}: {exc}")
    if os.environ.get("MODEL_PIN_GATE_LIST_FAILURES"):
        for line in failed:
            print(f"spawn-pins FAIL {line}", file=sys.stderr)
    if failed:
        return False, f"{len(cases) - len(failed)}/{len(cases)} cases pass; first: {failed[0]}"
    return True, f"{len(cases)} cases"


def main() -> int:
    rows: list[tuple[str, str, str, str]] = []
    failures = 0
    cases = load_cases()
    if not cases:
        rows.append(("FAIL", "SUITE", "fixtures-present", "no RED/GREEN fixture JSON files found"))
        failures += 1

    for group, path, fixture in cases:
        ok, detail = run_hook(fixture)
        status = "PASS" if ok else "FAIL"
        if not ok:
            failures += 1
        rows.append((status, group.upper(), path.name, detail))

    for name, fn in (
        ("malformed-stdin-fail-open", verify_fail_open),
        ("transcript-path-tail", verify_transcript_path_tail),
        ("dispatch-check", verify_dispatch_check),
        ("measure-first", verify_measure_first),
        ("spawn-pins", verify_spawn_pins),
    ):
        ok, detail = fn()
        status = "PASS" if ok else "FAIL"
        if not ok:
            failures += 1
        rows.append((status, "HOOK", name, detail))

    print("| status | group | case | detail |")
    print("|---|---|---|---|")
    for status, group, name, detail in rows:
        print(f"| {status} | {group} | {name} | {detail} |")
    print(f"\nTotals: {len(rows) - failures}/{len(rows)} passing")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
