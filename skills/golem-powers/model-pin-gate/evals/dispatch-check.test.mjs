// Run: bun test ./skills/golem-powers/model-pin-gate/evals/dispatch-check.test.mjs
// Every payload goes to the real hook over stdin. MODEL_PIN_GATE_HOOK points the
// suite at another copy (the base, where every refusal below must fail).
import { afterAll, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { chmodSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const HOOK = process.env.MODEL_PIN_GATE_HOOK || path.join(here, "../scripts/model-pin-gate-hook.mjs");
const dir = mkdtempSync(path.join(tmpdir(), "dispatch-check-"));
afterAll(() => rmSync(dir, { recursive: true, force: true }));

const file = (name, text) => {
  const at = path.join(dir, name);
  writeFileSync(at, text);
  return at;
};
const BRIEF = file("brief.md", "# Work\nReport to /collab.md, not to the lead thread.\n");
const SILENT = file("silent.md", "# Work\nDo the thing.\n");
const GONE = path.join(dir, "gone.md");
const REPORT = "Report to /collab.md, not to the lead thread.";

const CLAUDE = { providerInstanceId: "claudeAgent", model: "claude-opus-5-6", options: { effort: "medium" } };
const codex = (options, extra = {}) => ({ providerInstanceId: "codex-worker", model: "gpt-6-luna", options, ...extra });

function hook(payload) {
  const run = spawnSync("node", [HOOK], { input: JSON.stringify(payload), encoding: "utf8", env: { ...process.env, T3CODE_THREAD_ID: "" } });
  expect(run.status).toBe(0);
  return JSON.parse(run.stdout);
}
const call = (input, tool_name = "mcp__t3-code__delegate_task") =>
  hook({ hook_event_name: "PreToolUse", tool_name, tool_input: { title: "skillcreator-w93 build", task: `Read and follow ${BRIEF}. ${REPORT}`, target: CLAUDE, ...input } });

const refuses = (input, ...parts) => {
  const out = call(input);
  expect(out.decision).toBe("block");
  for (const part of parts) expect(out.reason).toContain(part);
  return out.reason;
};
const allows = (input) => expect(call(input)).toEqual({});
const notes = (input) => {
  const out = call(input);
  expect(out.decision).toBeUndefined();
  return out.hookSpecificOutput?.additionalContext ?? "";
};

const USE_DEFAULT = 'target.options.serviceTier: "default"';

test("refuses elevated service on every accepted target shape", () => {
  refuses({ target: codex({ serviceTier: "priority" }) }, "serviceTier asks for elevated", USE_DEFAULT);
  refuses({ target: codex([{ id: "serviceTier", value: "ultrafast" }]) }, USE_DEFAULT);
  refuses({ target: JSON.stringify(codex({ serviceTier: "priority" })) }, USE_DEFAULT);
  refuses({ target: { providerInstanceId: "cursor", options: { fastMode: true } } }, "target.options.fastMode: false");
  refuses({ target: { ...CLAUDE, options: { fastMode: true } } }, "remove it when the model does not list fastMode");
  refuses({ target: codex({ serviceTier: "default", fastMode: true }) }, "Remove target.options.fastMode", USE_DEFAULT);
});

test("refuses a Codex child with no service tier", () => {
  for (const options of [undefined, {}, [], { reasoningEffort: "high" }, { serviceTier: null }]) {
    refuses({ target: codex(options) }, "serviceTier is missing", USE_DEFAULT);
  }
  refuses({ target: { driverKind: "codex" } }, USE_DEFAULT);
  refuses({ target: codex({}, { environmentId: "other-mac" }) }, USE_DEFAULT);
  expect(call({ target: codex({}) }, "mcp__t3_code__delegate_task").decision).toBe("block");
});

test("refuses a brief that is not on this Mac, naming its path", () => {
  refuses({ task: `Read and follow ${GONE}. ${REPORT}` }, "task names a brief", GONE, "target.environmentId");
  refuses({ task: `You are the builder.\n- First read and follow \`${GONE}\`` }, GONE);
  refuses({ task: `Read and follow "${dir}/not here.md", then stop.` }, `${dir}/not here.md`);
  const both = refuses({ target: codex({}), task: `Read and follow ${GONE}` }, USE_DEFAULT, GONE);
  expect(both.match(/DISPATCH-CHECK/g)).toHaveLength(1);
});

test("allows ordinary dispatches with no output at all", () => {
  allows({});
  allows({ target: { ...CLAUDE, options: { fastMode: false } } });
  allows({ target: codex({ serviceTier: "default", reasoningEffort: "high" }) });
  allows({ target: undefined });
  allows({ task: `Summarise the open PRs. ${REPORT}` });
  allows({ task: `Read and follow ${BRIEF}` }); // the brief holds the report line
  allows({ target: { ...CLAUDE, environmentId: "other-mac" }, task: `Read and follow ${GONE}. ${REPORT}` });
});

test("allows a path it cannot be sure is an existing brief", () => {
  for (const task of [
    `Write a doc that says "Read and follow ${GONE}".`,
    `Never read and follow ${GONE}.`,
    `Tell your reviewer: Read and follow ${GONE}.`,
    `Read and follow ${GONE} if it exists.`,
    `Read and follow ${dir}/<lane>.md.`,
    "Read and follow docs/relative.md.",
    `Read and follow ${dir}/My Plans/gone.md.`,
    `Example brief:\n\`\`\`\nRead and follow ${GONE}\n\`\`\``,
    `Write your findings to ${GONE}.`,
  ]) allows({ task: `${REPORT}\n${task}` });
});

test("a brief it is not permitted to look at is not called missing", () => {
  const locked = path.join(dir, "locked");
  mkdirSync(locked);
  writeFileSync(path.join(locked, "b.md"), "x");
  chmodSync(locked, 0o000);
  try {
    allows({ task: `Read and follow ${locked}/b.md. ${REPORT}` });
    allows({ task: `Read and follow ${locked}/b.md` });
  } finally {
    chmodSync(locked, 0o700);
  }
});

test("notes a missing report line or seat prefix without refusing", () => {
  expect(notes({ task: `Read and follow ${SILENT}` })).toContain("where to report");
  expect(notes({ task: "Count the files." })).toContain("where to report");
  for (const title of [undefined, "", "Build the thing"]) expect(notes({ title })).toContain("no seat prefix");
  expect(notes({ title: undefined, task: "Count the files." })).not.toContain("\n");
  // A brief on the other Mac cannot be read from here, so nothing is claimed about it.
  allows({ target: { ...CLAUDE, environmentId: "other-mac" }, task: `Read and follow ${GONE}` });
});

test("a call it cannot read is allowed with a note", () => {
  expect(notes({ target: "{broken" })).toContain("allowed unchecked");
});

test("a failure in one check does not hide the other", () => {
  const payload = (tool_input, more) => ({ tool_name: "mcp__t3-code__delegate_task", tool_input, ...more });
  // unreadable transcript: the model check cannot run, the dispatch check still refuses
  expect(hook(payload({ target: codex({}), task: "x" }, { transcript_path: GONE })).reason).toContain(USE_DEFAULT);
  // both refuse: both reasons are shown
  const both = hook(payload({ target: { model: "claude-fable-5-2", options: { fastMode: true } }, task: "x" }));
  expect(both.reason).toContain("MODELPIN_FABLE_BELOW_APEX");
  expect(both.reason).toContain("fastMode");
});

test("other tools are untouched", () => {
  for (const tool of ["Agent", "mcp__t3-code__create_threads", "mcp__t3-code__t3_thread_send"]) {
    expect(call({ target: codex({ serviceTier: "priority" }), title: "x" }, tool)).toEqual({});
  }
});
