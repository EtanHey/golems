#!/usr/bin/env node
// Every golem-powers skill ships evals/evals.json with at least MINIMUM usable cases.
//
//   check-skill-evals.mjs                 CI: no skill is short unless skill-evals-debt.json lists its exact
//                                         count. A listed count may not fall and must be updated when it rises.
//   check-skill-evals.mjs --skill <name>  Audit: this one skill is tracked and meets the minimum. Ignores the
//                                         debt list, so a listed skill fails here.
//   --base <commit>                       Pull requests: the debt list may not gain a skill or lower a count
//                                         that it had at this commit.
//   --root <checkout>                     Check another checkout.
//
// Exit 0 passes, 1 names what is missing, 2 could not check.
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, realpathSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const SKILLS = "skills/golem-powers";
const DEBT = "scripts/ci/skill-evals-debt.json";
const MINIMUM = 5;
const USAGE = "usage: check-skill-evals.mjs [--root <checkout>] [--skill <name> | --base <commit>]";
const skillFile = (skill) => `${SKILLS}/${skill}/SKILL.md`;
const evalsFile = (skill) => `${SKILLS}/${skill}/evals/evals.json`;

// Field names and shapes the committed suites use.
const LIST_KEYS = ["evals", "cases", "scenarios"];
const isText = (value) => typeof value === "string" && value.trim() !== "";
const isRecord = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const holdsText = (value) =>
  isText(value) || (value !== null && typeof value === "object" && Object.values(value).some(holdsText));
// A statement to score: plain text, or a record that spells it out. A name or type alone does not.
const isStatement = (value) =>
  isText(value) || (isRecord(value) && ["description", "text", "claim"].some((key) => isText(value[key])));
const areStatements = (value) => Array.isArray(value) && value.length > 0 && value.every(isStatement);
// A named expected value; false and 0 are real expectations, null and blank text are not.
const isExpectedValue = (value) =>
  isText(value) || typeof value === "number" || typeof value === "boolean" ||
  (Array.isArray(value) ? value.some(isExpectedValue) : hasExpectations(value));
function hasExpectations(value) {
  return isRecord(value) && Object.values(value).some(isExpectedValue);
}

function taskOf(item) {
  if (isText(item.prompt)) return item.prompt;
  if (isText(item.given)) return item.given;
  return isText(item.input) || (isRecord(item.input) && holdsText(item.input)) ? item.input : undefined;
}
const hasCheck = (item) =>
  areStatements(item.assertions) || areStatements(item.expected_behaviors) || hasExpectations(item.expect);

// One text per task whatever the key order: keys sorted at every level, arrays kept in order.
const sortKeys = (value) =>
  Array.isArray(value) ? value.map(sortKeys)
  : isRecord(value) ? Object.fromEntries(Object.keys(value).sort().map((key) => [key, sortKeys(value[key])]))
  : value;

// Cases with a task and something to score; copies of one task count once.
export function countUsableCases(text) {
  const suite = JSON.parse(text);
  const list = Array.isArray(suite) ? suite : LIST_KEYS.map((key) => suite?.[key]).find(Array.isArray);
  if (!list) throw new Error(`no case list (expected an array under ${LIST_KEYS.join(", ")})`);
  const usable = list.filter((item) => isRecord(item) && taskOf(item) !== undefined && hasCheck(item));
  return new Set(usable.map((item) => JSON.stringify(sortKeys(taskOf(item))))).size;
}

// Tracked files only: an ignored or never-added suite does not ship.
const trackedFiles = (root) =>
  new Set(execFileSync("git", ["-C", root, "ls-files", "-z", "--", SKILLS], { encoding: "utf8" }).split("\0"));

const readCount = (root, skill) => countUsableCases(readFileSync(join(root, evalsFile(skill)), "utf8"));
const tooFew = (skill, count) => `${evalsFile(skill)}: ${count} usable cases; a skill ships with at least ${MINIMUM}`;

export function checkOneSkill(root, skill) {
  if (!/^[a-z0-9][a-z0-9-]*$/.test(skill)) {
    throw new Error(`"${skill}" is not a skill name; give the folder name under ${SKILLS}, without a path`);
  }
  const tracked = trackedFiles(root);
  if (!tracked.has(skillFile(skill))) {
    return { problems: [`${skillFile(skill)} is not tracked; check the name, or git add a new skill first`] };
  }
  if (!tracked.has(evalsFile(skill))) {
    return { problems: [`${evalsFile(skill)} is not tracked; a skill ships with at least ${MINIMUM} usable cases`] };
  }
  try {
    const count = readCount(root, skill);
    return { problems: count < MINIMUM ? [tooFew(skill, count)] : [], summary: `${skill} ships ${count} usable cases` };
  } catch (error) {
    return { problems: [`${evalsFile(skill)}: ${error.message}`] };
  }
}

// The debt list at the base commit, or null when the base has none yet (the commit that adds it).
function baseDebt(root, base) {
  const listed = execFileSync("git", ["-C", root, "ls-tree", "--name-only", base, "--", DEBT], { encoding: "utf8" });
  if (listed.trim() === "") return null;
  const text = execFileSync("git", ["-C", root, "show", `${base}:${DEBT}`], { encoding: "utf8" });
  return new Map(Object.entries(JSON.parse(text)));
}

const inBaseTree = (root, base, skill) =>
  execFileSync("git", ["-C", root, "ls-tree", "--name-only", base, "--", skillFile(skill)], { encoding: "utf8" }).trim() !== "";

// Skills git sees as moved since the base (old SKILL.md -> new SKILL.md), as new name -> old name.
function movedSkills(root, base) {
  const out = execFileSync("git", ["-C", root, "diff", "--cached", "-M", "--name-status", "-z", base, "--", SKILLS], {
    encoding: "utf8",
  }).split("\0");
  const moved = new Map();
  for (let i = 0; i < out.length; i++) {
    if (!out[i].startsWith("R")) continue;
    const [from, to] = [out[i + 1], out[i + 2]];
    i += 2;
    const name = (file) => file.match(/^skills\/golem-powers\/([^/]+)\/SKILL\.md$/)?.[1];
    if (name(from) && name(to)) moved.set(name(to), name(from));
  }
  return moved;
}

export function checkAllSkills(root, base) {
  const tracked = trackedFiles(root);
  const skills = [...tracked]
    .map((file) => file.split("/")[2])
    .filter((skill, index, all) => all.indexOf(skill) === index && tracked.has(skillFile(skill)));
  if (!skills.length) throw new Error(`no tracked ${SKILLS}/*/SKILL.md under ${root}`);
  const debt = new Map(Object.entries(JSON.parse(readFileSync(join(root, DEBT), "utf8"))));
  const before = base === undefined ? null : baseDebt(root, base);
  const moved = before ? movedSkills(root, base) : new Map();

  const problems = [];
  const isNew = `is new in the list; a new skill ships with at least ${MINIMUM} usable cases`;
  for (const [skill, allowed] of debt) {
    if (!Number.isInteger(allowed) || allowed < 0 || allowed >= MINIMUM) {
      problems.push(`${DEBT}: ${skill} must be a whole number from 0 to ${MINIMUM - 1}`);
    }
    if (!skills.includes(skill)) problems.push(`${DEBT}: ${skill} is not a skill any more; remove it`);
    if (base === undefined) continue;
    if (!before) {
      // The base has no list yet: only a skill already in the base tree may be listed.
      if (!inBaseTree(root, base, skill)) problems.push(`${DEBT}: ${skill} ${isNew}`);
      continue;
    }
    // A renamed listed skill keeps its entry. A git rename means the old SKILL.md is gone, and an old
    // entry left in the list fails above as no longer a skill.
    const from = before.has(skill) ? skill : moved.get(skill);
    if (!before.has(from)) {
      problems.push(`${DEBT}: ${skill} ${isNew}`);
    } else if (allowed < before.get(from)) {
      problems.push(`${DEBT}: ${skill} is listed as ${allowed}, down from ${before.get(from)}; restore its cases`);
    }
  }
  for (const skill of skills) {
    let count = 0;
    if (tracked.has(evalsFile(skill))) {
      try {
        count = readCount(root, skill);
      } catch (error) {
        problems.push(`${evalsFile(skill)}: ${error.message}`);
        continue;
      }
    }
    const allowed = debt.get(skill);
    if (allowed === undefined) {
      if (count < MINIMUM) problems.push(tooFew(skill, count));
    } else if (count < allowed) {
      problems.push(`${evalsFile(skill)}: ${count} usable cases, down from ${allowed}; restore them`);
    } else if (count > allowed) {
      const fix = count < MINIMUM ? `set it to ${count}` : "remove it";
      problems.push(`${DEBT}: ${skill} now has ${count} usable cases, listed as ${allowed}; ${fix}`);
    }
  }
  const summary = `${skills.length} skills scanned, no new gaps; ${debt.size} known short skills remain in ${DEBT}`;
  return { problems, summary };
}

function parseArguments(args) {
  const options = { root: join(dirname(fileURLToPath(import.meta.url)), "../..") };
  for (let i = 0; i < args.length; i += 2) {
    if (!["--root", "--skill", "--base"].includes(args[i]) || args[i + 1] === undefined) throw new Error(USAGE);
    options[args[i].slice(2)] = args[i + 1];
  }
  if (options.skill !== undefined && options.base !== undefined) throw new Error(USAGE);
  return { root: resolve(options.root), skill: options.skill, base: options.base };
}

if (process.argv[1] && existsSync(process.argv[1]) && realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url))) {
  try {
    const { root, skill, base } = parseArguments(process.argv.slice(2));
    const { problems, summary } = skill === undefined ? checkAllSkills(root, base) : checkOneSkill(root, skill);
    for (const problem of problems) console.error(`skill-evals: ${problem}`);
    if (problems.length) process.exitCode = 1;
    else console.log(`skill-evals: ${summary}`);
  } catch (error) {
    console.error(`skill-evals: ${error.message}`);
    process.exitCode = 2;
  }
}
