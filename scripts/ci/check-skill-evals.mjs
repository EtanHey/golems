#!/usr/bin/env node
// Every golem-powers skill ships evals/evals.json with at least MINIMUM usable cases.
// A usable case has a task (what the agent is given) and a check (what is scored); copies count once.
// Skills already below the minimum are listed with their exact count in skill-evals-debt.json. That
// count may not fall, and must be updated when it rises, so the list only ever shrinks toward empty.
// Usage: check-skill-evals.mjs [--root <checkout>]
import { execFileSync } from "node:child_process";
import { readFileSync, realpathSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const SKILLS = "skills/golem-powers";
const DEBT = "scripts/ci/skill-evals-debt.json";
const MINIMUM = 5;
// Field names the committed suites already use.
const LIST_KEYS = ["evals", "cases", "scenarios"];
const TASK_KEYS = ["prompt", "input", "given"];
const CHECK_KEYS = ["assertions", "expected_behaviors", "expect"];

function filled(value) {
  if (typeof value === "string") return value.trim() !== "";
  if (value && typeof value === "object") return Object.values(value).some(filled);
  return typeof value === "number" || typeof value === "boolean";
}

export function countUsableCases(text) {
  const suite = JSON.parse(text);
  const list = Array.isArray(suite) ? suite : LIST_KEYS.map((key) => suite?.[key]).find(Array.isArray);
  if (!list) throw new Error(`no case list (expected an array under ${LIST_KEYS.join(", ")})`);
  const tasks = new Set();
  for (const item of list) {
    const task = TASK_KEYS.map((key) => item?.[key]).find(filled);
    if (task !== undefined && CHECK_KEYS.some((key) => filled(item[key]))) tasks.add(JSON.stringify(task));
  }
  return tasks.size;
}

export function checkSkillEvals(root) {
  // Tracked files only: an ignored or uncommitted suite does not ship.
  const tracked = new Set(
    execFileSync("git", ["-C", root, "ls-files", "-z", "--", SKILLS], { encoding: "utf8" }).split("\0"),
  );
  const skills = [...tracked]
    .map((file) => file.split("/"))
    .filter((parts) => parts.length === 4 && parts[3] === "SKILL.md")
    .map((parts) => parts[2]);
  if (!skills.length) throw new Error(`no tracked ${SKILLS}/*/SKILL.md under ${root}`);
  const debt = new Map(Object.entries(JSON.parse(readFileSync(join(root, DEBT), "utf8"))));

  const problems = [];
  for (const [skill, allowed] of debt) {
    if (!Number.isInteger(allowed) || allowed < 0 || allowed >= MINIMUM) {
      problems.push(`${DEBT}: ${skill} must be a whole number from 0 to ${MINIMUM - 1}`);
    }
    if (!skills.includes(skill)) problems.push(`${DEBT}: ${skill} is not a skill any more; remove it`);
  }
  for (const skill of skills) {
    const file = `${SKILLS}/${skill}/evals/evals.json`;
    let count = 0;
    if (tracked.has(file)) {
      try {
        count = countUsableCases(readFileSync(join(root, file), "utf8"));
      } catch (error) {
        problems.push(`${file}: ${error.message}`);
        continue;
      }
    }
    const allowed = debt.get(skill);
    if (allowed === undefined) {
      if (count < MINIMUM) problems.push(`${file}: ${count} usable cases; a skill ships with at least ${MINIMUM}`);
    } else if (count < allowed) {
      problems.push(`${file}: ${count} usable cases, down from ${allowed}; restore them`);
    } else if (count > allowed) {
      const fix = count < MINIMUM ? `set it to ${count}` : "remove it";
      problems.push(`${DEBT}: ${skill} now has ${count} usable cases, listed as ${allowed}; ${fix}`);
    }
  }
  return { problems, skills: skills.length, debt: debt.size };
}

if (process.argv[1] && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const args = process.argv.slice(2);
    if (args.length && (args.length !== 2 || args[0] !== "--root")) throw new Error("expected --root <checkout>");
    const root = resolve(args[1] ?? join(dirname(fileURLToPath(import.meta.url)), "../.."));
    const { problems, skills, debt } = checkSkillEvals(root);
    for (const problem of problems) console.error(`skill-evals: ${problem}`);
    if (problems.length) process.exitCode = 1;
    else console.log(`skill-evals: ${skills} skills checked, ${debt} still listed as short in ${DEBT}`);
  } catch (error) {
    console.error(`skill-evals: ${error.message}`);
    process.exitCode = 2;
  }
}
