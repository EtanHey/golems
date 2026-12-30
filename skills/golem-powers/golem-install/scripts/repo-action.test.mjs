import { afterEach, describe, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, readdirSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { decideAllRepoActions, decideRepoAction } from "./repo-action.mjs";

const skill = fileURLToPath(new URL("../", import.meta.url));
const powers = join(skill, "..");
const exceptions = new Set([
  "golem-install/scripts/ci/check-skill-library.mjs", // repository catalog audit
  "golem-install/scripts/release/install.sh", // remote release URL
  "golem-install/scripts/sync/sync-config.sh", // runs in an existing checkout
  "golem-install/scripts/sync/mcp_policy.py", // used by checkout sync
  "golem-install/scripts/hooks/manifest.json", // checkout hook registry
  "golem-install/scripts/hooks/install-hooks.sh", // installs from GOLEMS_DIR
  "golem-install/scripts/tests/test-cleanup-legacy-commands.bats", // regression suite
  "ecosystem-health/evals/evals.json", // context hygiene evaluation cases
  "never-fabricate/evals/evals.json", // surface sweep grader
  "never-fabricate/scripts/__tests__/verify-before-relay.test.mjs", // checker regression suite
  "never-fabricate/hooks/tests/test_stamp_lint.py", // hook regression suite
  "golem-install/INSTALL_PROMPT.md", // points back to the download instructions
  "golem-install/work-machine/hooks/sync-guard-shared.mjs", // generator credit in bundled hooks
]);

function requiredFiles(name, dir) {
  const files = new Set(readdirSync(dir, { recursive: true }).filter(
    (path) => statSync(join(dir, path)).isFile() && !exceptions.has(name + "/" + path)
  ));
  const needed = new Set(["SKILL.md"]);
  // Directory links, named agent, and helpers selected indirectly at runtime.
  if (name === "coach") needed.add("agents/coach-mail.md");
  if (name === "never-fabricate") needed.add("scripts/probes.sh");
  if (name === "golem-install") {
    needed.add("scripts/check-deps.sh");
    for (const folder of ["references", "workflows"]) {
      for (const page of readdirSync(join(dir, folder))) needed.add(folder + "/" + page);
    }
  }
  for (const path of needed) {
    const text = readFileSync(join(dir, path), "utf8");
    // Keep catching dangling wizard paths even when the source file is missing.
    if (name === "golem-install" && (path === "SKILL.md" || /^(references|workflows)\//.test(path))) {
      for (const [file] of text.matchAll(/\b(?:scripts|references|workflows|work-machine)\/[\w./-]+\.\w+/g)) {
        if (!exceptions.has(name + "/" + file)) needed.add(file);
      }
    }
    for (const [token] of text.matchAll(/[\w./-]+\.[\w-]+/g)) {
      const relative = join(path, "..", token.replace(/^script_dir\//i, ""));
      if (files.has(relative)) needed.add(relative);
      // A command may prefix a skill path with an absolute checkout path.
      const parts = token.split("/");
      while (parts.length) {
        const suffix = parts.join("/");
        if (files.has(suffix)) needed.add(suffix);
        parts.shift();
      }
    }
    if (path === "work-machine/GUIDE.md" || path === "work-machine/company-reader/PROMPT.md") {
      for (const [, link] of text.matchAll(/\]\((?!https?:|#)([^)#]+)/g)) {
        needed.add(join(path, "..", link));
      }
    }
    if (text.includes("](adapters/)")) {
      for (const file of files) if (file.startsWith("adapters/")) needed.add(file);
    }
    if (path.startsWith("work-machine/hooks/") && path.endsWith(".mjs")) {
      needed.add(path.replace(/\.mjs$/, ".samples.json"));
    }
  }
  return [...needed].sort();
}

const guides = readdirSync(powers).filter((name) => statSync(join(powers, name)).isDirectory()
  && readdirSync(join(powers, name)).includes("INSTALL_PROMPT.md"));

function downloads(guide) {
  const lists = [...guide.replaceAll("\\\n", " ").matchAll(/for f in (.*?); do\s+(?:mkdir .*?\s+)?curl -fsSL "\$(BASE|RAW)\/\$f" -o "\$DEST\/\$f"/g)];
  const paths = (source) => lists.filter(([, , from]) => from === source)
    .flatMap(([, files]) => files.trim().split(/\s+/));
  return { lists, local: paths("BASE"), root: paths("RAW") };
}

const missingFiles = (name, guide) => requiredFiles(name, join(powers, name))
  .filter((path) => !downloads(guide).local.includes(path));

test("a guide that drops a needed file is named with that file", () => {
  expect(guides.length).toBeGreaterThan(10);
  for (const name of guides) {
    const guide = readFileSync(join(powers, name, "INSTALL_PROMPT.md"), "utf8");
    const dropped = requiredFiles(name, join(powers, name)).at(-1);
    expect(missingFiles(name, guide.replace(dropped, "")), name).toEqual([dropped]);
  }
});

test("a guide with one download command per file is not read as complete", () => {
  const guide = 'curl -sL "https://example.com/SKILL.md" -o ~/.claude/skills/whats-new/SKILL.md';
  expect(missingFiles("whats-new", guide)).toContain("SKILL.md");
});

for (const name of guides) {
  const dir = join(powers, name);
  test(name + " no-clone guide covers pages and runtime files", () => {
    const guide = readFileSync(join(dir, "INSTALL_PROMPT.md"), "utf8");
    expect(guide.match(/curl /g)?.length, name + " needs one shared download list")
      .toBe(name === "golem-install" ? 2 : 1);
    expect(guide).toContain("/" + name + "/INSTALL_PROMPT.md");
    const { lists, local, root } = downloads(guide);
    const missing = missingFiles(name, guide);
    expect(missing, name + " missing " + missing.join(", ")).toEqual([]);
    expect(new Set([...local, ...root]).size).toBe(local.length + root.length);
    for (const path of local) expect(statSync(join(dir, path)).isFile()).toBe(true);
    for (const path of root) expect(statSync(join(powers, "../..", path)).isFile()).toBe(true);
    expect(guide.match(/curl /g)?.length).toBe(lists.length);
    if (name === "golem-install") {
      expect(guide).toContain("Manual equivalent");
      expect(root).toEqual(expect.arrayContaining([
        "release-gate.json", "scripts/model-roles.mjs", "scripts/ci/check-model-role-drift.mjs",
        "standards/model-roles.json", "standards/model-roles.schema.json", "config/codex/config.toml",
        "config/codex/agents/recon.toml", "config/codex/agents/packet.toml",
      ]));
    }
  });
}

const manifest = {
  repositories: {
    "EtanHey/brainlayer": {
      artifact: { kind: "macos-app", identifier: "BrainBar" },
    },
    "EtanHey/golems": {
      artifact: { kind: "none" },
      reason: "consumed from the repo checkout via symlinked skills",
    },
  },
};

const tempDirs = [];

afterEach(() => {
  while (tempDirs.length > 0) rmSync(tempDirs.pop(), { recursive: true, force: true });
});

describe("wizard repo action", () => {
  test("module import tolerates a missing virtual argv path", () => {
    const dir = mkdtempSync(join(tmpdir(), "repo-action-import-"));
    tempDirs.push(dir);
    const missingPath = join(dir, "missing-virtual-entry");
    const moduleUrl = pathToFileURL(fileURLToPath(new URL("./repo-action.mjs", import.meta.url))).href;
    const source = `process.argv[1] = ${JSON.stringify(missingPath)}; await import(${JSON.stringify(moduleUrl)}); process.stdout.write("imported\\n");`;

    const result = spawnSync("node", ["--input-type=module", "-e", source], { encoding: "utf8" });
    expect(result.status).toBe(0);
    expect(result.stdout).toBe("imported\n");
    expect(result.stderr).toBe("");
  }, 15_000); // spawns node through a virtual argv path; a cold runner can exceed the 5s default

  test("node CLI executes through a symlink and fails closed for a garbage role", () => {
    const dir = mkdtempSync(join(tmpdir(), "repo-action-symlink-"));
    tempDirs.push(dir);
    const symlinkPath = join(dir, "repo-action.mjs");
    const manifestPath = join(dir, "release-gate.json");
    symlinkSync(fileURLToPath(new URL("./repo-action.mjs", import.meta.url)), symlinkPath);
    writeFileSync(manifestPath, JSON.stringify(manifest));

    const valid = spawnSync("node", [symlinkPath, "daemon-host", manifestPath], { encoding: "utf8" });
    expect(valid.status).toBe(0);
    expect(valid.stdout.trim()).not.toBe("");
    expect(JSON.parse(valid.stdout)).toHaveLength(2);

    const garbage = spawnSync("node", [symlinkPath, "garbage", manifestPath], { encoding: "utf8" });
    expect(garbage.status).not.toBe(0);
  }, 15_000); // spawns node through a symlink; a cold runner can exceed the 5s default

  test("installable repo on a workspace is installed, never cloned", () => {
    expect(decideRepoAction(manifest, "brainlayer", "workspace")).toEqual({
      action: "INSTALL",
      artifact: "macos-app:BrainBar",
      reason: "brainlayer is distributed as macos-app:BrainBar",
    });
  });

  test("installable repo on a daemon host is installed, never cloned", () => {
    expect(decideRepoAction(manifest, "brainlayer", "daemon-host")).toEqual({
      action: "INSTALL",
      artifact: "macos-app:BrainBar",
      reason: "brainlayer is distributed as macos-app:BrainBar",
    });
  });

  test("kind none repo on a workspace may be cloned", () => {
    expect(decideRepoAction(manifest, "golems", "workspace")).toEqual({
      action: "CLONE",
      artifact: null,
      reason: "consumed from the repo checkout via symlinked skills",
    });
  });

  test("real release gate routes golems workspaces through the bootstrap installer", () => {
    const releaseGate = JSON.parse(readFileSync(new URL("../../../../release-gate.json", import.meta.url), "utf8"));
    expect(decideRepoAction(releaseGate, "EtanHey/golems", "workspace")).toMatchObject({
      action: "INSTALL",
      artifact: "github-release:golems",
      installCommand: "curl -fsSL https://raw.githubusercontent.com/EtanHey/golems/master/scripts/release/install.sh | sh -s -- --channel nightly",
    });
  });

  test("kind none repo on a daemon host is refused with the reason", () => {
    expect(decideRepoAction(manifest, "golems", "daemon-host")).toEqual({
      action: "REFUSE",
      artifact: null,
      reason: "daemon-host machines use installed artifacts and never clone repositories; golems has no installable artifact",
    });
  });

  for (const machineRole of [undefined, "laptop"]) {
    test(`${machineRole ?? "missing"} machine role refuses every repo`, () => {
      expect(decideRepoAction(manifest, "brainlayer", machineRole)).toMatchObject({
        action: "REFUSE",
        reason: `machineRole must be exactly workspace or daemon-host; received ${machineRole ?? "missing"}`,
      });
      expect(decideRepoAction(manifest, "golems", machineRole)).toMatchObject({
        action: "REFUSE",
        reason: `machineRole must be exactly workspace or daemon-host; received ${machineRole ?? "missing"}`,
      });
    });
  }

  test("repo absent from the release gate is refused", () => {
    expect(decideRepoAction(manifest, "orchestrator", "workspace")).toEqual({
      action: "REFUSE",
      artifact: null,
      reason: "orchestrator is not classified in release-gate.json; refusing to clone",
    });
  });

  test("ambiguous basenames are refused while enumeration retains qualified slugs", () => {
    const collisionManifest = {
      repositories: {
        "EtanHey/tool": { artifact: { kind: "none" }, reason: "primary checkout" },
        "SomebodyElse/tool": { artifact: { kind: "macos-app", identifier: "OtherTool" } },
      },
    };

    expect(decideRepoAction(collisionManifest, "tool", "workspace")).toEqual({
      action: "REFUSE",
      artifact: null,
      reason: "tool matches multiple repositories in release-gate.json; use a qualified slug",
    });
    expect(decideAllRepoActions(collisionManifest, "workspace").map(({ repo, action }) => ({ repo, action }))).toEqual([
      { repo: "EtanHey/tool", action: "CLONE" },
      { repo: "SomebodyElse/tool", action: "INSTALL" },
    ]);
  });
});
