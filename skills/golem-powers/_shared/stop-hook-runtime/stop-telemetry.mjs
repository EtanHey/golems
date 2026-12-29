#!/usr/bin/env node
import { appendFileSync, mkdirSync, renameSync, rmdirSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { spawn } from "node:child_process";

const MAX_CAPTURE_BYTES = 512 * 1024;
const USE_PROCESS_GROUP = process.platform !== "win32";

function usage() {
  process.stderr.write("usage: stop-telemetry.mjs <hook_name> [--timeout-ms <ms>] -- <command> [args...]\n");
  process.exit(64);
}

function appendBounded(chunks, total, chunk) {
  if (total >= MAX_CAPTURE_BYTES) return total;
  const remaining = MAX_CAPTURE_BYTES - total;
  chunks.push(Buffer.from(chunk.subarray(0, remaining)));
  return total + Math.min(chunk.length, remaining);
}

function parsedJson(chunks) {
  try {
    const text = Buffer.concat(chunks).toString("utf8").trim();
    return text ? JSON.parse(text) : null;
  } catch {
    return null;
  }
}

// The reader publishes its read receipt first; a quiet advisory adds a second
// line. Lines merge in order; an unparseable line is ignored.
function parsedReceipt(chunks) {
  const lines = Buffer.concat(chunks).toString("utf8").split(/\r?\n/).filter((line) => line.trim());
  let receipt = null;
  for (const line of lines) {
    try {
      const value = JSON.parse(line);
      if (value && typeof value === "object" && !Array.isArray(value)) receipt = { ...receipt, ...value };
    } catch {
      // A torn receipt line cannot alter the decision row.
    }
  }
  return receipt;
}

function classifyDecision(output, { exitCode, timedOut, spawnError, emptyStdout, receipt }) {
  if (spawnError || timedOut || exitCode !== 0) return "error";
  if (emptyStdout) return "allow";
  if (!output || typeof output !== "object" || Array.isArray(output)) return "error";
  if (output.decision === "block") return "block";
  // A gate that logged its advisory instead of rendering it prints {}.
  if (receipt?.advisoryRendered === false && Object.keys(output).length === 0) return "advisory";
  if (typeof output.systemMessage === "string") {
    // A gate advisory (GO-5 E2) quotes transcript evidence; its words are not a status.
    if (/^[A-Z][A-Z-]* advisory\b/.test(output.systemMessage)) return "advisory";
    if (/\bskipp?ed\b/i.test(output.systemMessage)) return "skipped";
    if (/\berror\b/i.test(output.systemMessage)) return "error";
    return "advisory";
  }
  if (Object.keys(output).length === 0) return "allow";
  return "allow";
}

const separator = process.argv.indexOf("--");
if (separator < 3) usage();

const hookName = process.argv[2];
const command = process.argv[separator + 1];
const args = process.argv.slice(separator + 2);
if (!hookName || !command) usage();
// Installer passes the manifest row budget; unconfigured calls retain 30s.
if (separator !== 3 && !(separator === 5 && process.argv[3] === "--timeout-ms")) usage();
const rowTimeoutMs = separator === 5 ? Number(process.argv[4]) : 30000;
if (!Number.isFinite(rowTimeoutMs) || rowTimeoutMs <= 0) usage();

const startedAtMs = Date.now();
const requestedTimeoutMs = Number(process.env.STOP_TELEMETRY_TIMEOUT_MS ?? rowTimeoutMs);
const timeoutMs = Number.isFinite(requestedTimeoutMs) && requestedTimeoutMs > 0
  ? Math.min(requestedTimeoutMs, rowTimeoutMs) : rowTimeoutMs;
const logPath =
  process.env.STOP_TELEMETRY_LOG_PATH ??
  join(homedir(), ".claude", "hooks", "stop-decisions.jsonl");

let timedOut = false;
let spawnError = null;
let terminationExitCode = null;
let stdinBytes = 0;
let stdoutBytes = 0;
let receiptBytes = 0;
const stdoutChunks = [];
const receiptChunks = [];

const child = spawn(command, args, {
  env: { ...process.env, STOP_TELEMETRY_FD: "3" },
  detached: USE_PROCESS_GROUP,
  stdio: ["pipe", "pipe", "pipe", "pipe"],
});

process.stdin.on("data", (chunk) => {
  stdinBytes += chunk.length;
});
process.stdin.pipe(child.stdin);
child.stdin.on("error", (error) => {
  if (error.code !== "EPIPE") spawnError = error;
});

child.stdout.on("data", (chunk) => {
  process.stdout.write(chunk);
  stdoutBytes = appendBounded(stdoutChunks, stdoutBytes, chunk);
});
child.stderr.pipe(process.stderr);
child.stdio[3].on("data", (chunk) => {
  receiptBytes = appendBounded(receiptChunks, receiptBytes, chunk);
});

function signalChild(signal) {
  if (USE_PROCESS_GROUP && Number.isInteger(child.pid)) {
    try {
      process.kill(-child.pid, signal);
      return;
    } catch {
      // Fall back to the direct child if the process group already disappeared.
    }
  }
  child.kill(signal);
}

for (const [signal, exitCode] of [["SIGTERM", 143], ["SIGINT", 130], ["SIGHUP", 129]]) {
  process.on(signal, () => {
    if (terminationExitCode !== null) return;
    terminationExitCode = exitCode;
    signalChild(signal);
    process.stdin.unpipe(child.stdin);
    process.stdin.destroy();
    child.stdin.end();
    // Keep this timer alive even if the direct child closes its pipes first:
    // a descendant may ignore the forwarded signal without holding a pipe.
    setTimeout(() => signalChild("SIGKILL"), 100);
  });
}

const killTimer = setTimeout(() => {
  timedOut = true;
  signalChild("SIGKILL");
}, timeoutMs);
killTimer.unref();

function appendDecision(line) {
  // Serialize the size check through the append so two finishers cannot
  // replace the same archive twice. A killed writer may leave its lock.
  const lock = logPath + ".lock";
  for (let attempt = 0; attempt < 50; attempt++) {
    try {
      mkdirSync(lock);
    } catch (error) {
      if (error.code !== "EEXIST") break;
      try {
        if (Date.now() - statSync(lock).mtimeMs > 60000) rmdirSync(lock);
      } catch {
        // Another writer may already have released it.
      }
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 2);
      continue;
    }
    try {
      const size = statSync(logPath, { throwIfNoEntry: false })?.size ?? 0;
      if (size + Buffer.byteLength(line) > 8 * 1024 * 1024) {
        renameSync(logPath, logPath + ".1");
      }
    } catch {
      // Even if rotation fails, keep recording decisions.
    } finally {
      try {
        appendFileSync(logPath, line);
      } finally {
        rmdirSync(lock);
      }
    }
    return;
  }
  // Never hold up a hook indefinitely for telemetry.
  appendFileSync(logPath, line);
}

function writeTelemetry(exitCode, signal) {
  const endedAtMs = Date.now();
  const output = parsedJson(stdoutChunks);
  const emptyStdout = Buffer.concat(stdoutChunks).toString("utf8").trim().length === 0;
  const receipt = parsedReceipt(receiptChunks);
  const decision = classifyDecision(output, { exitCode, timedOut, spawnError, emptyStdout, receipt });
  const row = {
    schema: "golems.stop-decision.v1",
    hook: hookName,
    startedAtMs,
    endedAtMs,
    durationMs: endedAtMs - startedAtMs,
    decision,
    exitCode,
    signal: signal ?? null,
    timedOut,
    stdinBytes,
    transcriptBytesRead: Number(receipt?.transcriptBytesRead ?? 0),
    transcriptBytesTotal: Number(receipt?.transcriptBytesTotal ?? 0),
    transcriptTail: receipt?.transcriptTail === true,
    stateBytesRead: Number(receipt?.stateBytesRead ?? 0),
    stateFilesAttempted: Number(receipt?.stateFilesAttempted ?? 0),
    bytesRead: Number(receipt?.bytesRead ?? stdinBytes),
  };
  if (typeof receipt?.advisoryRendered === "boolean") row.advisoryRendered = receipt.advisoryRendered;
  try {
    appendDecision(`${JSON.stringify(row)}\n`);
  } catch {
    // Telemetry must never turn a hook failure into a different hook failure.
  }
}

child.on("error", (error) => {
  spawnError = error;
  clearTimeout(killTimer);
  writeTelemetry(127, null);
  process.exit(127);
});

child.on("close", (code, signal) => {
  clearTimeout(killTimer);
  const exitCode = terminationExitCode ?? (timedOut ? 124 : code ?? 1);
  writeTelemetry(exitCode, signal);
  process.exitCode = exitCode;
});
