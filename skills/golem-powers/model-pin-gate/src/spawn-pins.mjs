// Every T3 spawn names its provider instance, its model and its effort (canon #5).
// Covers delegate_task, t3_thread_launch and each thread of create_threads, from every
// seat. A follow-up message (t3_thread_send) is not a spawn and is not checked here.

import { readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const T3_PREFIXES = ["mcp__t3-code__", "mcp__t3_code__"];
// Option ids the T3 catalogs use for effort, per provider.
const EFFORT_OPTIONS = ["effort", "reasoningEffort", "reasoning_effort", "reasoning", "thought_level", "thinking_level"];
const EFFORT_HINT = EFFORT_OPTIONS.join(", ");
// The checked-in, dated T3 catalogs: macs.<mac>.<providerInstanceId>.<model> = [option ids].
const CATALOG_DIR = fileURLToPath(new URL("../../../../standards/evidence/", import.meta.url));

function t3Tool(name) {
  const raw = String(name ?? "");
  const prefix = T3_PREFIXES.find((p) => raw.startsWith(p));
  return prefix ? raw.slice(prefix.length) : "";
}

function isObject(value) {
  return value != null && typeof value === "object" && !Array.isArray(value);
}

function text(value) {
  return typeof value === "string" ? value.trim() : "";
}

// T3 takes options as an object; the inherited form is [{ id, value }]. Both count.
function hasEffort(options) {
  if (Array.isArray(options)) {
    return options.some((o) => isObject(o) && EFFORT_OPTIONS.includes(o.id) && text(o.value));
  }
  if (!isObject(options)) return false;
  return EFFORT_OPTIONS.some((id) => text(options[id]));
}

let catalogCache;
function latestCatalog() {
  if (catalogCache !== undefined) return catalogCache;
  catalogCache = null;
  try {
    const files = readdirSync(CATALOG_DIR).filter((f) => /^t3-catalogs-\d{4}-\d{2}-\d{2}\.json$/.test(f)).sort();
    if (files.length) catalogCache = JSON.parse(readFileSync(CATALOG_DIR + files[files.length - 1], "utf8"));
  } catch { /* no snapshot here: no model is known to lack an effort option */ }
  return catalogCache;
}

// True only when the snapshot lists this model on this instance and no Mac's entry has an
// effort option, so T3 would refuse one.
function takesNoEffort(instance, model) {
  const macs = latestCatalog()?.macs;
  if (!isObject(macs)) return false;
  const entries = Object.values(macs).map((mac) => mac?.[instance]?.[model]).filter(Array.isArray);
  return entries.length > 0 && entries.every((ids) => !ids.some((id) => EFFORT_OPTIONS.includes(id)));
}

// A selection that is not an object (a string that was not JSON, null, a list) cannot be read,
// so it counts as naming nothing.
function readSelection(selection) {
  return isObject(selection) ? selection : {};
}

function parsedObject(value) {
  if (typeof value !== "string") return null;
  try {
    const parsed = JSON.parse(value);
    return isObject(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

// T3 also takes a target or modelSelection sent as JSON text. Parse it once, at the entry, so every
// rule sees the same object. Text that is not a JSON object is left as it is (and counts as unpinned).
// delegateTargetWasText lets the Fable-seat rule keep its old answer for a text target.
export function parseTextSelections(payload) {
  const none = { payload, delegateTargetWasText: false };
  if (!isObject(payload)) return none;
  const tool = t3Tool(payload.tool_name ?? payload.toolName);
  const key = payload.tool_input != null ? "tool_input" : "toolInput";
  const input = payload[key];
  if (!tool || !isObject(input)) return none;
  const field = tool === "t3_thread_launch" ? "modelSelection" : "target";
  if (tool === "create_threads") {
    if (!Array.isArray(input.threads)) return none;
    const threads = input.threads.map((t) => {
      const target = isObject(t) ? parsedObject(t.target) : null;
      return target ? { ...t, target } : t;
    });
    return { payload: { ...payload, [key]: { ...input, threads } }, delegateTargetWasText: false };
  }
  if (tool !== "delegate_task" && tool !== "t3_thread_launch") return none;
  const selection = parsedObject(input[field]);
  if (!selection) return none;
  return {
    payload: { ...payload, [key]: { ...input, [field]: selection } },
    delegateTargetWasText: tool === "delegate_task",
  };
}

// One spawn's selection: what is missing, and the exact fields to add.
function missingPins(selection, fields) {
  const sel = readSelection(selection);
  // t3_thread_launch: T3's decoder falls back to the legacy modelSelection.provider.
  const instance = text(sel[fields.instance]) || (fields.legacyInstance && !(fields.instance in sel) ? text(sel[fields.legacyInstance]) : "");
  const model = text(sel[fields.model]);
  const missing = [];
  if (!instance) missing.push(`${fields.at}.${fields.instance}: "<provider instance>"`);
  if (!model) missing.push(`${fields.at}.${fields.model}: "<model>"`);
  if (!hasEffort(sel.options) && !(instance && model && takesNoEffort(instance, model))) {
    missing.push(`${fields.at}.options.<effort option>: "<level>" (the option name the model lists in orchestrator_capabilities: ${EFFORT_HINT})`);
  }
  return missing;
}

const TARGET = { instance: "providerInstanceId", model: "model" };

// Returns a violation object, or null when every spawn in the call is pinned or the input
// is malformed (fail-open, as for the other rules).
export function checkSpawnPins(payload) {
  if (!isObject(payload)) return null;
  const tool = t3Tool(payload.tool_name ?? payload.toolName);
  const input = payload.tool_input ?? payload.toolInput;
  if (!tool || !isObject(input)) return null;

  const gaps = [];
  if (tool === "delegate_task") {
    const missing = missingPins(input.target, { ...TARGET, at: "target" });
    if (missing.length) gaps.push({ where: "delegate_task", missing });
  } else if (tool === "t3_thread_launch") {
    const missing = missingPins(input.modelSelection, { instance: "instanceId", legacyInstance: "provider", model: "model", at: "modelSelection" });
    if (missing.length) gaps.push({ where: "t3_thread_launch", missing });
  } else if (tool === "create_threads") {
    if (!Array.isArray(input.threads)) return null;
    input.threads.forEach((thread, i) => {
      const missing = missingPins(isObject(thread) ? thread.target : null, { ...TARGET, at: `threads[${i}].target` });
      const title = isObject(thread) ? text(thread.title) : "";
      if (missing.length) gaps.push({ where: `create_threads thread ${i}${title ? ` ("${title}")` : ""}`, missing });
    });
  } else {
    return null;
  }
  if (!gaps.length) return null;

  return {
    code: "MODELPIN_SPAWN_UNPINNED",
    evidence: gaps.map((g) => `${g.where} is missing ${g.missing.length === 1 ? "a pin" : "pins"}`).join("; "),
    action: `add ${gaps.map((g) => g.missing.join(", ")).join("; ")}`,
  };
}
