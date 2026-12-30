import { afterEach, describe, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, readdirSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { decideAllRepoActions, decideRepoAction } from "./repo-action.mjs";

const skill = fileURLToPath(new URL("../", import.meta.url));
const read = (file) => readFileSync(join(skill, file), "utf8");

function wizardDownloads() {
  const section = read("INSTALL_PROMPT.md").split("## Wizard Bundle (no clone)")[1].split("\n## ")[0];
  const [prompt, manual] = section.split("Manual equivalent:");
  const lists = [...manual.replaceAll("\\\n", " ").matchAll(/for f in (.*?); do\s+curl -fsSL "\$(BASE|RAW)\/\$f" -o "\$DEST\/\$f"/g)];
  const files = (source) => lists.filter(([, , from]) => from === source)
    .flatMap(([, paths]) => paths.trim().split(/\s+/));
  const local = files("BASE");
  const root = files("RAW");
  if (manual.includes('curl -fsSL "$BASE/SKILL.md" -o "$DEST/SKILL.md"')) local.push("SKILL.md");
  return { prompt, local, root };
}

test("the no-clone wizard downloads the skill pages and their runtime files", () => {
  const { prompt, local, root } = wizardDownloads();
  const checkoutOnly = new Set([
    "scripts/ci/check-skill-library.mjs", // repository catalog audit
    "scripts/release/install.sh", // remote release URL
    "scripts/sync/sync-config.sh", // runs in an existing checkout
    "scripts/sync/mcp_policy.py", // used by checkout sync
    "scripts/hooks/manifest.json", // checkout hook registry
    "scripts/hooks/install-hooks.sh", // installs from GOLEMS_DIR
    "scripts/tests/test-cleanup-legacy-commands.bats", // regression suite
  ]);
  const pages = ["SKILL.md", ...["references", "workflows"].flatMap((dir) =>
    readdirSync(join(skill, dir)).map((name) => dir + "/" + name))];
  const needed = new Set([...pages, "scripts/check-deps.sh"]);
  for (const page of pages) {
    for (const [path] of read(page).matchAll(/\b(?:scripts|references|workflows|work-machine)\/[\w./-]+\.\w+/g)) {
      if (!checkoutOnly.has(path)) needed.add(path);
    }
  }
  for (const page of ["work-machine/GUIDE.md", "work-machine/company-reader/PROMPT.md"]) {
    for (const [, link] of read(page).matchAll(/\]\((?!https?:|#)([^)#]+)/g)) {
      needed.add(join(page, "..", link));
    }
  }
  for (const path of needed) {
    if (path.startsWith("scripts/")) {
      for (const [, name] of read(path).matchAll(/(?:from ["']\.\/|\$script_dir\/)([\w-][\w.-]*)/gi)) {
        needed.add("scripts/" + name);
      }
    }
    if (path.startsWith("work-machine/hooks/")) needed.add(path.replace(/\.mjs$/, ".samples.json"));
  }
  expect([...needed].filter((path) => !local.includes(path))).toEqual([]);
  expect(root).toEqual(expect.arrayContaining([
    "release-gate.json", "scripts/model-roles.mjs", "scripts/ci/check-model-role-drift.mjs",
    "standards/model-roles.json", "standards/model-roles.schema.json", "config/codex/config.toml",
    "config/codex/agents/recon.toml", "config/codex/agents/packet.toml",
  ]));
  expect(prompt).toContain("Manual equivalent");
});

test("every file the no-clone wizard downloads exists once in the repository", () => {
  const { local, root } = wizardDownloads();
  expect(local.length).toBeGreaterThan(30);
  expect(new Set([...local, ...root]).size).toBe(local.length + root.length);
  for (const path of local) expect(statSync(join(skill, path)).isFile()).toBe(true);
  for (const path of root) expect(statSync(join(skill, "../../..", path)).isFile()).toBe(true);
});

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
