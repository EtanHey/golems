import { afterEach, expect, test, setDefaultTimeout } from "bun:test";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";

import { CANON_END, CANON_START, lintCanonDrift, scanRouting } from "../ci/canon-drift-lint.mjs";

// These tests spawn node/bun; a cold CI runner can exceed bun's 5s default.
setDefaultTimeout(15_000);

const here = path.dirname(fileURLToPath(import.meta.url));
const scriptPath = path.join(here, "..", "ci", "canon-drift-lint.mjs");
const tempDirs = [];

function routingFixture() {
  const fixture = makeFixture();
  const routingRoot = path.dirname(fixture.canonPath);
  const file = "skills/example/SKILL.md";
  const scanned = path.join(routingRoot, file);
  mkdirSync(path.dirname(scanned), { recursive: true });
  writeFileSync(scanned, "# Rules\nCodex implements.\n");
  const row = { file, marker: "Codex implements.", class: "MOVE", reason: "Live route /agent-routing does not hold yet", tag: "agent-routing-move", count: 1 };
  const routingAllowlistPath = path.join(routingRoot, "allowlist.json");
  const allow = (rows = [row]) => writeFileSync(routingAllowlistPath, JSON.stringify({ exclusions: rows }));
  allow();
  const options = { ...fixture, routingRoot, routingAllowlistPath, check: true, routingScan: [scanned] };
  return { scanned, row, allow, options };
}

test("routing allowlist admits reviewed baseline but rejects new restatements and duplicate copies", () => {
  const { scanned, options } = routingFixture();
  const baseline = lintCanonDrift(options);
  expect(baseline.exitCode).toBe(0);
  expect(baseline.routing.exemptions).toHaveLength(1);
  // Repeated CLI paths must not count the same file twice.
  expect(lintCanonDrift({ ...options, routingScan: [scanned, scanned] }).exitCode).toBe(0);
  for (const extra of ["Claude reviews.", "Codex implements."]) {
    writeFileSync(scanned, `Codex implements.\n${extra}\n`);
    const result = lintCanonDrift(options);
    expect(result.exitCode, extra).toBe(1);
    expect(result.routing.hits).toHaveLength(1);
  }
});

test("routing allowlist rejects stale markers, changed lines, deleted files and omitted scans", () => {
  const { scanned, row, allow, options } = routingFixture();
  allow([{ ...row, marker: "Opus reviews." }]);
  expect(lintCanonDrift(options).routing.stale).toHaveLength(1);
  allow();
  writeFileSync(scanned, "Codex implements. Claude reviews.\n");
  expect(lintCanonDrift(options).exitCode).toBe(1); // exact marker, not substring
  writeFileSync(scanned, "# Routing: /agent-routing\n");
  expect(lintCanonDrift(options).routing.stale).toHaveLength(1);
  rmSync(scanned);
  expect(lintCanonDrift({ ...options, routingScan: [] }).exitCode).toBe(1);
});

test("routing allowlist validates reasons, classes, counts, tags and duplicate rows", () => {
  const { row, allow, options } = routingFixture();
  for (const invalid of [
    { ...row, reason: " " }, { ...row, marker: "" }, { ...row, marker: "a\nb" },
    { ...row, class: "anything" }, { ...row, count: 0 }, { ...row, count: 1.5 },
    { ...row, tag: undefined }, { ...row, class: "DATA" }, { ...row, file: "../other.md" },
  ]) {
    allow([invalid]);
    expect(() => lintCanonDrift(options)).toThrow(/routing allowlist/);
  }
  // The temporary POINTER class is gone: a restatement is replaced by a pointer, not allowlisted.
  for (const invalid of [{ ...row, class: "POINTER", tag: "ssot-sweep" }, { ...row, tag: "ssot-sweep" }]) {
    allow([invalid]);
    expect(() => lintCanonDrift(options)).toThrow(/routing allowlist/);
  }
  allow([row, row]);
  expect(() => lintCanonDrift(options)).toThrow(/duplicate/);
  // A row may name its line by digest instead of text, never by both and never by a malformed digest.
  const { marker, ...bare } = row;
  const digest = `sha256:${createHash("sha256").update(marker).digest("hex")}`;
  for (const invalid of [{ ...row, digest }, { ...bare, digest: digest.slice(7) }, { ...bare, digest: `${digest}0` }, bare]) {
    allow([invalid]);
    expect(() => lintCanonDrift(options)).toThrow(/routing allowlist/);
  }
  allow([{ ...bare, digest }]);
  expect(lintCanonDrift(options).exitCode).toBe(0);
  allow([{ ...bare, digest }, { ...row, count: 1 }]);
  expect(lintCanonDrift(options).routing.stale).toHaveLength(1);
  // A file row carries scope "file" alone: no marker, digest or count, and no other scope.
  const fileRow = { file: row.file, scope: "file", class: "FUNCTIONAL", reason: "Resolves its model with the script" };
  for (const invalid of [{ ...fileRow, marker }, { ...fileRow, digest }, { ...fileRow, count: 1 }, { ...fileRow, scope: "line" }, { ...fileRow, reason: "" }]) {
    allow([invalid]);
    expect(() => lintCanonDrift(options)).toThrow(/routing allowlist/);
  }
  allow([fileRow, fileRow]);
  expect(() => lintCanonDrift(options)).toThrow(/duplicate/);
  for (const classification of ["DATA", "FUNCTIONAL", "FALSE POSITIVE"]) {
    allow([{ ...row, class: classification, tag: undefined }]);
    expect(lintCanonDrift(options).exitCode).toBe(0);
  }
});

test("routing exemptions survive line shifts but never bypass canon routing or the SSOT exemption", () => {
  const { scanned, options } = routingFixture();
  writeFileSync(scanned, "# Added heading\n\nCodex implements.\n");
  expect(lintCanonDrift(options).exitCode).toBe(0);
  writeFileSync(options.canonPath, `${CANON_START}\nCodex implements.\n${CANON_END}`);
  expect(lintCanonDrift(options).routing.hits).toHaveLength(1);
  const ssot = path.join(options.routingRoot, "skills/golem-powers/agent-routing/SKILL.md");
  mkdirSync(path.dirname(ssot), { recursive: true });
  writeFileSync(ssot, "Claude reviews. Opus.\n");
  writeFileSync(options.canonPath, canonBlock);
  expect(lintCanonDrift({ ...options, routingScan: [scanned, ssot] }).exitCode).toBe(0);
});

test("CLI routing allowlist option fails on an unlisted new routing assignment", () => {
  const { scanned, options, allow } = routingFixture();
  allow([]);
  const run = spawnSync("node", [scriptPath, "--check", "--canon", options.canonPath,
    "--installed", options.installedPath, "--routing-allowlist", options.routingAllowlistPath,
    "--routing-scan", scanned], { encoding: "utf8" });
  expect(run.status).toBe(1);
  expect(JSON.parse(run.stdout).routing.hits).toHaveLength(1);
});

const contractIds = [
  "agent-routing",
  "PR-loop",
  "never-fabricate",
  "done = user-visible",
  "models",
  "launchers",
  "monitors/collabs",
  "orchestration",
];

const canonBlock = `${CANON_START}
# FLEET CANON

1. **agent-routing** - Routing: /agent-routing; the reviewer is always the other vendor.
2. **PR-loop** - branch to merge; reports carry PR URLs.
3. **never-fabricate** - read files, run commands, verify outputs before claims.
4. **done = user-visible** - done means the user can see or use the result.
5. **models** - launcher policy owns model selection.
6. **launchers** - repoGolem launcher names are hyphen-stripped.
7. **monitors/collabs** - claim, guard, post DONE, harvest, close.
8. **orchestration** - one workflow per cluster, routed through leads.
${CANON_END}`;

function makeFixture() {
  const dir = mkdtempSync(path.join(tmpdir(), "canon-drift-"));
  tempDirs.push(dir);
  const canonPath = path.join(dir, "fleet-canon.md");
  const installedPath = path.join(dir, "CLAUDE.md");
  writeFileSync(
    canonPath,
    [
      "# Fleet Canon Source",
      "",
      canonBlock,
      "",
      "## Overlap Reconciliation",
      "",
      "| Contract | Current homes | Canon action |",
      "|---|---|---|",
      "| agent-routing | skill | canon owns |",
    ].join("\n"),
  );
  return { canonPath, installedPath };
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop();
    if (dir) rmSync(dir, { recursive: true, force: true });
  }
});

test("not-installed path exits cleanly when installed block is absent", () => {
  const { canonPath, installedPath } = makeFixture();
  writeFileSync(installedPath, "# User CLAUDE\n\nNo fleet canon block yet.\n");

  const result = lintCanonDrift({ canonPath, installedPath, check: true });

  expect(result.status).toBe("not-installed");
  expect(result.ok).toBe(true);
  expect(result.exitCode).toBe(0);
  expect(result.source.sections).toEqual(contractIds);
});

test("in-sync path matches hash and section set via fixture install block", () => {
  const { canonPath, installedPath } = makeFixture();
  writeFileSync(installedPath, `# User CLAUDE\n\n${canonBlock}\n`);

  const result = lintCanonDrift({ canonPath, installedPath, check: true });

  expect(result.status).toBe("in-sync");
  expect(result.ok).toBe(true);
  expect(result.exitCode).toBe(0);
  expect(result.source.hash).toBe(result.installed.hash);
  expect(result.installed.sections).toEqual(contractIds);
});

test("drift path flags mutated installed hash and section set", () => {
  const { canonPath, installedPath } = makeFixture();
  const mutatedBlock = canonBlock
    .replace("done = user-visible", "done is merged")
    .replace("user can see or use the result", "branch is merged");
  writeFileSync(installedPath, `# User CLAUDE\n\n${mutatedBlock}\n`);

  const result = lintCanonDrift({ canonPath, installedPath, check: true });

  expect(result.status).toBe("drift");
  expect(result.ok).toBe(false);
  expect(result.exitCode).toBe(1);
  expect(result.drift.hashMismatch).toBe(true);
  expect(result.drift.missingSections).toEqual(["done = user-visible"]);
  expect(result.drift.extraSections).toEqual(["done is merged"]);
});

test("--check exits zero for not-installed and non-zero for drift", () => {
  const notInstalled = makeFixture();
  writeFileSync(notInstalled.installedPath, "# User CLAUDE\n");

  const okRun = spawnSync(process.execPath, [
    scriptPath,
    "--check",
    "--canon",
    notInstalled.canonPath,
    "--installed",
    notInstalled.installedPath,
  ], { encoding: "utf8" });
  expect(okRun.status).toBe(0);
  expect(okRun.stdout).toContain("not-installed");

  const drift = makeFixture();
  writeFileSync(
    drift.installedPath,
    `# User CLAUDE\n\n${canonBlock.replace("monitors/collabs", "monitors only")}\n`,
  );
  const driftRun = spawnSync(process.execPath, [
    scriptPath,
    "--check",
    "--canon",
    drift.canonPath,
    "--installed",
    drift.installedPath,
  ], { encoding: "utf8" });
  expect(driftRun.status).toBe(1);
  expect(driftRun.stdout).toContain("drift");
});

test("node CLI executes through a symlink", () => {
  const { canonPath, installedPath } = makeFixture();
  writeFileSync(installedPath, `# User CLAUDE\n\n${canonBlock}\n`);
  const symlinkPath = path.join(path.dirname(canonPath), "canon-drift-lint.mjs");
  symlinkSync(scriptPath, symlinkPath);

  const result = spawnSync("node", [
    symlinkPath,
    "--check",
    "--canon",
    canonPath,
    "--installed",
    installedPath,
  ], { encoding: "utf8" });

  expect(result.status).toBe(0);
  expect(result.stdout.trim()).not.toBe("");
  expect(JSON.parse(result.stdout)).toMatchObject({ status: "in-sync" });
}, 15_000); // spawns node through a symlink; a cold runner can exceed the 5s default

test("module import tolerates a missing virtual argv path", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "canon-drift-import-"));
  tempDirs.push(dir);
  const missingPath = path.join(dir, "missing-virtual-entry");
  const moduleUrl = pathToFileURL(scriptPath).href;
  const source = `process.argv[1] = ${JSON.stringify(missingPath)}; await import(${JSON.stringify(moduleUrl)}); process.stdout.write("imported\\n");`;

  const result = spawnSync("node", ["--input-type=module", "-e", source], { encoding: "utf8" });
  expect(result.status).toBe(0);
  expect(result.stdout).toBe("imported\n");
  expect(result.stderr).toBe("");
});

test("--check fails for installed file with START marker but no END marker and keeps bytes unchanged", () => {
  const { canonPath, installedPath } = makeFixture();
  writeFileSync(canonPath, `# Fleet Canon Source\n\n${canonBlock}\n`);
  const beforeText = "# User CLAUDE\n<!-- FLEET_CANON_START -->\n1. **agent-routing** - truncated\n";
  writeFileSync(installedPath, beforeText);

  const checkRun = spawnSync(process.execPath, [
    scriptPath,
    "--check",
    "--canon",
    canonPath,
    "--installed",
    installedPath,
  ], { encoding: "utf8" });

  expect(checkRun.status).toBe(1);
  expect(checkRun.stderr).toContain("missing");
  expect(checkRun.stderr).toContain(CANON_START);
  expect(checkRun.stderr).toContain(CANON_END);
  const afterText = readFileSync(installedPath, "utf8");
  expect(afterText).toBe(beforeText);
});

test("--check fails for installed file with END marker but no START marker and keeps bytes unchanged", () => {
  const { canonPath, installedPath } = makeFixture();
  const beforeText = "# User CLAUDE\n1. **agent-routing** - truncated\n<!-- FLEET_CANON_END -->\n";
  writeFileSync(installedPath, beforeText);

  const checkRun = spawnSync(process.execPath, [
    scriptPath,
    "--check",
    "--canon",
    canonPath,
    "--installed",
    installedPath,
  ], { encoding: "utf8" });

  expect(checkRun.status).toBe(1);
  expect(checkRun.stderr).toContain("missing");
  expect(checkRun.stderr).toContain(CANON_START);
  const afterText = readFileSync(installedPath, "utf8");
  expect(afterText).toBe(beforeText);
});

test("--install fixes drift, preserves text outside markers, and exits in-sync", () => {
  const { canonPath, installedPath } = makeFixture();
  const outsidePrefix = "# User CLAUDE\nprefix outside marker block\n";
  const outsideSuffix = "\nfooter outside marker block\n";
  const driftedBlock = canonBlock
    .replace("monitors/collabs", "monitors only")
    .replace("route through leads", "route through leads quickly");
  writeFileSync(installedPath, `${outsidePrefix}${driftedBlock}${outsideSuffix}`);

  const installRun = spawnSync(process.execPath, [
    scriptPath,
    "--install",
    "--canon",
    canonPath,
    "--installed",
    installedPath,
  ], { encoding: "utf8" });

  expect(installRun.status).toBe(0);
  const result = JSON.parse(installRun.stdout);
  expect(result.status).toBe("in-sync");
  expect(result.exitCode).toBe(0);

  const afterInstallText = readFileSync(installedPath, "utf8");
  const markerStart = afterInstallText.indexOf(CANON_START);
  const markerEnd = afterInstallText.indexOf(CANON_END) + CANON_END.length;
  expect(markerStart).toBe(outsidePrefix.length);
  expect(afterInstallText.slice(0, markerStart)).toBe(outsidePrefix);
  expect(afterInstallText.slice(markerEnd)).toBe(outsideSuffix);
  expect(afterInstallText).toContain(canonBlock);
});

test("--install fails when installed file has no canon markers and does not modify bytes", () => {
  const { canonPath, installedPath } = makeFixture();
  const beforeInstallText = "# User CLAUDE\nNo markers here.\n";
  writeFileSync(installedPath, beforeInstallText);

  const installRun = spawnSync(process.execPath, [
    scriptPath,
    "--install",
    "--canon",
    canonPath,
    "--installed",
    installedPath,
  ], { encoding: "utf8" });

  expect(installRun.status).toBe(1);
  expect(installRun.stderr).toContain("missing canon block markers");
  const afterInstallText = readFileSync(installedPath, "utf8");
  expect(afterInstallText).toBe(beforeInstallText);
});

test("--install fails when installed file is missing", () => {
  const { canonPath, installedPath } = makeFixture();
  rmSync(installedPath, { force: true });

  const installRun = spawnSync(process.execPath, [
    scriptPath,
    "--install",
    "--canon",
    canonPath,
    "--installed",
    installedPath,
  ], { encoding: "utf8" });

  expect(installRun.status).toBe(1);
  expect(installRun.stderr).toContain("installed file missing");
  expect(existsSync(installedPath)).toBe(false);
});

test("--install fails for installed file with START marker but no END marker and keeps bytes unchanged", () => {
  const { canonPath, installedPath } = makeFixture();
  const beforeText = "# User CLAUDE\n<!-- FLEET_CANON_START -->\n1. **agent-routing** - truncated\n";
  writeFileSync(installedPath, beforeText);

  const installRun = spawnSync(process.execPath, [
    scriptPath,
    "--install",
    "--canon",
    canonPath,
    "--installed",
    installedPath,
  ], { encoding: "utf8" });

  expect(installRun.status).toBe(1);
  expect(installRun.stderr).toContain("starts with");
  expect(installRun.stderr).toContain("missing");
  const afterText = readFileSync(installedPath, "utf8");
  expect(afterText).toBe(beforeText);
});

test("routing check accepts the pointer canon and rejects historical master's assignments/models", () => {
  const { canonPath, installedPath } = makeFixture();
  const pointerCanon = readFileSync(path.join(here, "../../standards/fleet-canon.md"), "utf8");
  writeFileSync(canonPath, pointerCanon);
  expect(lintCanonDrift({ canonPath, installedPath, check: true }).exitCode).toBe(0);
  writeFileSync(canonPath, `${CANON_START}\nCodex implements, Opus reviews.\nDefault: Opus 5.5.\n${CANON_END}`);
  const result = lintCanonDrift({ canonPath, installedPath, check: true });
  expect(result.exitCode).toBe(1);
  expect(result.routing.hits.map(hit => hit.line)).toEqual([2, 3]);
  expect(result.routing.hits[0].message).toContain("routing lives in /agent-routing; models in standards/model-roles.json");
});

test("routing check covers model names, assignments, clause boundaries and generic laws", () => {
  const { canonPath, installedPath } = makeFixture();
  for (const text of ["Opus 5.5", "Sonnet", "Haiku", "Fable", "Sol", "Luna", "Terra", "Daybreak", "Blue model", "model: Blue", "gpt-6.1", "claude-opus-5", "claude-sonnet-5", "claude-haiku-5", "claude-fable-5", "Codex implements", "Claude reviews", "Cursor implementer", "Gemini reviewer", "Reviewer: Codex", "Blue reviews", "Codex\n  implements", "implementation: Claude", "Codex implement UX", "Claude implementing", "review by Codex", "Implementation goes to Codex", "Codex does the implementation", "Codex reviewers …"]) {
    writeFileSync(canonPath, `${CANON_START}\n${text}\n${CANON_END}`);
    expect(lintCanonDrift({ canonPath, installedPath, check: true }).exitCode, text).toBe(1);
  }
  for (const text of ["A gatherer never implements, reviews or decides.", "The reviewer is always the other vendor.", "The reviewer starts only after the implementer reports done.", "Cursor, including cursor-agent, is Auto-only: never pass a model flag or field.", "Keep to at most 5 parallel Claude lead tracks fleet-wide, staggered.", "Blue sky; reviewers record defects.", "Codex gathers; the reviewer is the other vendor.", "Claude orchestrates. The implementer reports done.", "Codex gathers\n\nThe reviewer reports done.", "Solution, lunar, terrestrial, blueprints."]) {
    writeFileSync(canonPath, `${CANON_START}\n${text}\n${CANON_END}`);
    expect(lintCanonDrift({ canonPath, installedPath, check: true }).exitCode, text).toBe(0);
  }
});

// Owner ruling, 23 Dec 2026: routing lives only in /agent-routing. Skill files also fail on an exact
// role id or model id from standards/model-roles.json; prose is judged by the reviewer, not a regex.
const skillScan = (text, file = "/repo/skills/sample/SKILL.md") => scanRouting(text, file, 0, { skill: true });
const { roles } = JSON.parse(readFileSync(path.join(here, "..", "..", "standards", "model-roles.json"), "utf8"));

test("skill files fail on every role id and model id that standards/model-roles.json lists", () => {
  const models = [...new Set(Object.values(roles).map(role => role.model))];
  expect(Object.keys(roles).length).toBeGreaterThan(5);
  for (const [rule, tokens] of [["role id", Object.keys(roles)], ["model id", models]]) {
    for (const token of tokens) {
      for (const text of [`Pin ${token} here.`, `Pin \`${token}\`.`, `| R1 | ${token} |`]) {
        const hits = skillScan(`# Skill\n\n${text}\n`);
        expect(hits.length, text).toBe(1);
        expect(hits[0].line, text).toBe(3);
        expect(hits[0].rules, text).toContain(rule);
      }
    }
  }
});

test("a checkout below fixtures still scans live skills", () => {
  for (const parent of ["/work", "/work/fixtures", "/work/evals"]) {
    const file = parent + "/repo/skills/sample/SKILL.md";
    expect(skillScan("Pin codex.implement.", file), file).toHaveLength(1);
  }
});

test("a checkout below evals still consumes its live routing exemption", () => {
  const { options, row } = routingFixture();
  const routingRoot = path.join(options.routingRoot, "evals", "repo");
  const scanned = path.join(routingRoot, row.file);
  const data = path.join(routingRoot, "skills/example/fixtures/skills/sample/SKILL.md");
  mkdirSync(path.dirname(data), { recursive: true });
  writeFileSync(scanned, row.marker);
  writeFileSync(data, row.marker);
  const { routing } = lintCanonDrift({ ...options, routingRoot, routingScan: [scanned, data] });
  expect(routing.hits).toEqual([]);
  expect(routing.exemptions).toHaveLength(1);
  expect(routing.stale).toEqual([]);
});

test("the exact rule takes whole ids only, and only in skill files outside the SSOT and data paths", () => {
  for (const text of ["Use claude.judgment.extra here.", "Use xclaude.judgment here.", "Use codex.implementer here.",
    "The claude judgment call.", "Run node scripts/model-roles.mjs <role> --field model."]) {
    expect(skillScan(`${text}\n`), text).toEqual([]);
  }
  expect(skillScan("Resolve claude.subagent.cheap.\n")[0].rules).toEqual(["role id"]);
  // The canon block and the two SSOT paths never get the exact rule; data paths are not scanned.
  expect(scanRouting("Resolve claude.judgment first.\n", "/repo/skills/sample/SKILL.md")).toEqual([]);
  for (const file of ["/repo/skills/golem-powers/agent-routing/SKILL.md", "/repo/standards/model-roles.json",
    "/repo/skills/sample/evals/RESULTS.md", "/repo/skills/sample/fixtures/run.md", "/repo/skills/vendor/x/SKILL.md"]) {
    expect(skillScan("| branch | claude.judgment | claude-sonnet-5-5 | Codex implements |\n", file), file).toEqual([]);
  }
  // Master's base rules are unchanged: a line they hit says so, beside the exact rule.
  const both = skillScan("Pin `codex.implement`, and Codex reviews the diff.\n");
  expect(both[0]).toMatchObject({ rules: ["role id"], base: true });
  expect(skillScan("Codex reviews the diff.\n")[0]).not.toHaveProperty("rules");
});

test("a file row exempts the exact ids in its file, never a base-rule hit, and goes stale with none left", () => {
  const { scanned, row, allow, options } = routingFixture();
  const fileRow = { file: row.file, scope: "file", class: "FUNCTIONAL", reason: "Resolves its models with the script" };
  writeFileSync(scanned, "# Rules\nResolve `claude.judgment` with the script.\nThen `codex.implement`.\n");
  allow([]);
  expect(lintCanonDrift(options).routing.hits.map(hit => hit.line)).toEqual([2, 3]);
  allow([fileRow]);
  const passed = lintCanonDrift(options);
  expect([passed.exitCode, passed.routing.exemptions.length, passed.routing.stale.length]).toEqual([0, 2, 0]);
  // A base-rule line in the same file still needs its own line row.
  writeFileSync(scanned, "# Rules\nResolve `claude.judgment` with the script.\nCodex implements.\n");
  expect(lintCanonDrift(options).routing.hits.map(hit => hit.line)).toEqual([3]);
  allow([fileRow, row]);
  expect(lintCanonDrift(options).exitCode).toBe(0);
  // With no exact id left, the file row is stale.
  writeFileSync(scanned, "# Rules\nCodex implements.\n");
  const stale = lintCanonDrift(options).routing.stale;
  expect(stale).toHaveLength(1);
  expect(stale[0]).toMatchObject({ file: row.file, scope: "file", matched: 0 });
});

test("CLI fails a skill file that names a role id and passes its pointer rewrite", () => {
  const { scanned, options, allow } = routingFixture();
  allow([]);
  const run = () => spawnSync("node", [scriptPath, "--check", "--canon", options.canonPath,
    "--installed", options.installedPath, "--routing-allowlist", options.routingAllowlistPath,
    "--routing-scan", scanned], { encoding: "utf8" });
  writeFileSync(scanned, "# Rules\nHand the parser to codex.implement.\n");
  const failed = run();
  expect(failed.status).toBe(1);
  expect(JSON.parse(failed.stdout).routing.hits[0].rules).toEqual(["role id"]);
  writeFileSync(scanned, "# Rules\nWho builds the parser: `/agent-routing` § Role Matrix.\n");
  const passed = run();
  expect(passed.status, passed.stdout + passed.stderr).toBe(0);
});

// #1576 review r1 NB2: Astra became the Codex default (owner ruling 2026-12-14), so it is a routing model name too.
test("scanRouting flags Astra like Sol, and not words that only contain it", () => {
  for (const text of ["Use Sol at medium.", "Use Astra at medium.", "Pin gpt-6.3-astra."]) {
    expect(scanRouting(`# Skill\n${text}\n`, "/repo/skills/sample/SKILL.md"), text).toHaveLength(1);
  }
  expect(scanRouting("# Skill\nAn astral, disastrous plan.\n", "/repo/skills/sample/SKILL.md")).toHaveLength(0);
});

test("routing check scans installed blocks, not source preambles or installed surroundings", () => {
  const { canonPath, installedPath } = makeFixture();
  const safe = `${CANON_START}\nRouting: /agent-routing.\n${CANON_END}`;
  writeFileSync(canonPath, `Opus reviews\n${safe}`);
  writeFileSync(installedPath, `Codex implements\n${safe}`);
  expect(lintCanonDrift({ canonPath, installedPath, check: true }).exitCode).toBe(0);
  writeFileSync(installedPath, `${CANON_START}\nCodex implements.\n${CANON_END}`);
  expect(lintCanonDrift({ canonPath, installedPath, check: true }).routing.hits).toContainEqual(expect.objectContaining({ path: installedPath, line: 2 }));
});

test("repeatable --routing-scan enforces whole files and exempts the two SSOT paths", () => {
  const { canonPath, installedPath } = makeFixture();
  writeFileSync(canonPath, `${CANON_START}\nRouting: /agent-routing.\n${CANON_END}`);
  const dir = path.dirname(canonPath);
  const first = path.join(dir, "AGENTS.md"), second = path.join(dir, "other.md");
  writeFileSync(first, "# Rules\nCodex implements.\n"); writeFileSync(second, "Opus 5.5\n");
  const run = (...files) => spawnSync("node", [scriptPath, "--canon", canonPath, "--installed", installedPath, ...files.flatMap(file => ["--routing-scan", file])], { encoding: "utf8" });
  const failed = run(first, second);
  expect(failed.status).toBe(1);
  expect(JSON.parse(failed.stdout).routing.hits).toHaveLength(2);
  for (const relative of ["skills/golem-powers/agent-routing/SKILL.md", "skills/golem-powers/agent-routing/references/models.md", "standards/model-roles.json", "standards/model-roles.schema.json"]) {
    const file = path.join(dir, relative); mkdirSync(path.dirname(file), { recursive: true }); writeFileSync(file, "Opus reviews");
    expect(run(file).status, relative).toBe(0);
  }
  expect(run(path.join(dir, "missing.md")).status).toBe(1);
});
