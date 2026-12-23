import { test, expect } from "bun:test";
import { Database } from "bun:sqlite";
import { mkdtempSync, readFileSync, rmSync, mkdirSync } from "node:fs";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { planCodexHooks } from "../hooks/codex-hooks-install.mjs";

const live = path.resolve(import.meta.dir, "../..");
const manifest = JSON.parse(readFileSync(path.join(live, "scripts/hooks/manifest.json")));
const tool = "mcp__t3_code__t3_thread_organize";
const lineage = { parentThreadId: null, relationshipToParent: null };
const settle = { action: "settle" };
const python = Bun.which("python3");

function registration(host, runtime, home) {
  if (runtime === "Codex") {
    const plan = planCodexHooks({ manifest, host, live, python, codexHome: home });
    const group = JSON.parse(plan.next).hooks.PreToolUse.find(g => new RegExp(g.matcher).test(tool));
    return group && { matcher: group.matcher, command: group.hooks[0].command };
  }
  const entry = manifest.hosts[host].find(e => e.id === "thread-settle-gate" && e.event === "PreToolUse" && new RegExp(e.matcher).test(tool));
  if (!entry) return;
  expect(entry.command).not.toContain("--fail-closed");
  return { matcher: entry.matcher, command: entry.command
    .replace("{python}", JSON.stringify(python))
    .replace("{hooks}/golems-fail-open.py", JSON.stringify(path.join(live, "scripts/hooks/fail-open.py")))
    .replace("{hooks}/" + entry.link, JSON.stringify(path.join(live, entry.source))) };
}

for (const runtime of ["Claude", "Codex"]) {
  test(runtime + " prevents accidental top-level settle and allows uncertain calls", () => {
    mkdirSync(path.join(live, "docs.local"), { recursive: true });
    const home = mkdtempSync(path.join(live, "docs.local/settle-"));
    const data = path.join(home, ".t3/userdata");
    mkdirSync(data, { recursive: true });
    const db = new Database(path.join(data, "statev2.sqlite"));
    try {
      db.exec("CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT PRIMARY KEY, payload_json TEXT, deleted_at TEXT, archived_at TEXT)");
      const set = state => db.run("INSERT OR REPLACE INTO orchestration_v2_projection_threads VALUES ('lead', ?, NULL, NULL)",
        [typeof state === "string" ? state : JSON.stringify(state)]);
      set({ lineage });
      const entry = registration("mbp", runtime, home);
      expect(registration("client", runtime, home)).toEqual(entry);
      function invoke(input = settle, caller = "lead", name = tool) {
        if (!entry || !new RegExp(entry.matcher).test(name)) return [0, "", ""];
        const event = { hook_event_name: "PreToolUse", session_id: "fixture", cwd: home,
          tool_name: name, tool_input: input, ...(runtime === "Codex" ? { turn_id: "turn", tool_use_id: "call" } : {}) };
        const r = spawnSync("/bin/sh", ["-c", entry.command], { encoding: "utf8",
          env: { HOME: home, PATH: process.env.PATH, T3CODE_THREAD_ID: caller },
          input: typeof input === "string" ? input : JSON.stringify(event) });
        return [r.status, r.stdout, r.stderr];
      }
      function deny(input, name) {
        const [status, out, err] = invoke(input, "lead", name);
        expect(status).toBe(2);
        const verdict = JSON.parse(out);
        expect(verdict.hookSpecificOutput.permissionDecision).toBe("deny");
        expect(verdict.reason).toBe("Pass the child's threadId to settle it. To settle this thread, pass threadId=\"lead\".");
        expect(err.trim()).toBe(verdict.reason);
      }
      const allow = (...args) => expect(invoke(...args)).toEqual([0, "", ""]);
      deny(settle);
      for (const server of ["t3_code", "t3-code", "t3_code_direct", "t3-code-direct", "t3code"])
        deny({ ...settle, threadId: "  " }, "mcp__" + server + "__t3_thread_organize");
      for (const action of ["snooze", "unsettle", "archive", "pin", "future"]) allow({ action });
      for (const threadId of ["lead", "child"]) allow({ ...settle, threadId });
      allow(settle, "lead", tool + "_other");
      allow(settle, "unknown");
      allow(settle, "");
      allow("{");
      db.exec("BEGIN EXCLUSIVE");
      allow();
      db.exec("ROLLBACK");
      db.exec("PRAGMA journal_mode=WAL");
      for (const state of [{ lineage: { ...lineage, parentThreadId: "parent" } },
        { lineage: { ...lineage, relationshipToParent: "delegate" } },
        { lineage, delegatedFrom: { environmentId: "remote", threadId: "parent" } },
        { lineage: {} }, {}, "{"]) {
        set(state);
        allow();
      }
      set({ lineage, delegatedFrom: null });
      deny(settle);
      db.exec("ALTER TABLE orchestration_v2_projection_threads RENAME COLUMN payload_json TO changed");
      allow();
      rmSync(path.join(data, "statev2.sqlite"));
      allow();
    } finally {
      db.close();
      rmSync(home, { recursive: true, force: true });
    }
  }, 15000);
}
