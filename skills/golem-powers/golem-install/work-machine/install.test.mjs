import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import * as fs from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { test } from "node:test";

function fixture(t) {
  const root = fs.mkdtempSync(join(tmpdir(), "work kit fixture "));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const kit = "skills/golem-powers/golem-install/work-machine";
  const source = "skills/golem-powers/local-skill";
  const home = join(root, "test home");
  const manifest = {
    version: 1,
    tiers: { small: ["local-skill"], medium: ["local-skill", "local-hook"], large: ["local-skill", "local-hook"] },
    items: {
      "local-skill": { kind: "skill", source, why: "Test skill", standingTokens: 4, onUseTokens: 10, dataOut: false },
      "local-hook": {
        kind: "hook", source: kit + "/hooks/local-hook.mjs", why: "Test hook",
        standingTokens: 0, onUseTokens: 3, dataOut: false, hook: { event: "PreToolUse", matcher: "Bash" },
      },
    },
    optIn: ["external-skill"],
    never: [],
  };
  function write(path, content) {
    const file = join(root, path);
    fs.mkdirSync(dirname(file), { recursive: true });
    fs.writeFileSync(file, content);
  }
  const save = () => write(kit + "/tiers.json", JSON.stringify(manifest));
  write(source + "/SKILL.md", "---\nname: local-skill\ndescription: Test skill\n---\nRead me.\n");
  write(manifest.items["local-hook"].source, `
    import { readFileSync } from "node:fs";
    if (JSON.parse(readFileSync(0, "utf8")).deny) console.log(JSON.stringify({
      hookSpecificOutput: { hookEventName: "PreToolUse", permissionDecision: "deny", permissionDecisionReason: "Fixture." }
    }));
  `);
  write(kit + "/hooks/local-hook.samples.json", JSON.stringify([
    { input: { deny: false }, expect: "allow" }, { input: { deny: true }, expect: "deny" },
  ]));
  save();
  const installer = join(root, kit, "install.mjs");
  fs.copyFileSync(new URL("./install.mjs", import.meta.url), installer);
  return {
    source, home, manifest, save, write,
    run: (tier, app, ...flags) => spawnSync(
      process.execPath, [installer, "--tier", tier, "--app", app, "--home", home, "--json", ...flags],
      { encoding: "utf8" },
    ),
  };
}

function result(run) {
  assert.equal(run.status, 0, run.stderr);
  return JSON.parse(run.stdout);
}

test("rehearsal rejects macOS commands in nested executable files", (t) => {
  const { source, write, run, home } = fixture(t);
  write(source + "/scripts/setup.sh", "#!/bin/sh\nbrew install example\n");
  assert.match(run("small", "claude", "--rehearse").stderr, /macOS-only.*setup\.sh/);
  assert.equal(fs.existsSync(home), false);
});

test("rehearsal rejects home paths in prose and fails for missing sources", (t) => {
  const { source, write, run, manifest, save } = fixture(t);
  write(source + "/reference.txt", ["/Users", "example", "work"].join("/"));
  assert.match(run("small", "claude", "--rehearse").stderr, /home path.*reference\.txt/);
  manifest.items["local-skill"].source += "-missing";
  save();
  assert.match(run("small", "claude", "--rehearse").stderr, /Missing source/);
});

for (const [app, appDir, file, skillsDir] of [
  ["claude", ".claude", "settings.json", ".claude"], ["codex", ".codex", "hooks.json", ".agents"],
]) {
  test(`${app} previews additions, copies skills, preserves settings and reruns cleanly`, (t) => {
    const { home, run, write } = fixture(t);
    const settings = join(home, appDir, file);
    const oldGroup = { matcher: "Bash", hooks: [{ type: "command", command: "existing-command" }] };
    const original = JSON.stringify({ customSetting: "existing value", hooks: { PreToolUse: [oldGroup] } });
    write(join("test home", appDir, file), original);
    const skill = join(home, skillsDir, "skills", "local-skill", "SKILL.md");
    const preview = result(run("medium", app));
    assert.equal(preview.totals.standingTokens, 4);
    assert.equal(preview.settings.add.length, 1);
    assert.doesNotMatch(JSON.stringify(preview), /existing value|existing-command/);
    assert.equal(fs.readFileSync(settings, "utf8"), original);
    assert.equal(fs.existsSync(skill), false);

    result(run("medium", app, "--apply"));
    const installed = fs.readFileSync(settings, "utf8");
    const parsed = JSON.parse(installed);
    assert.equal(parsed.customSetting, "existing value");
    assert.deepEqual(parsed.hooks.PreToolUse[0], oldGroup);
    const group = parsed.hooks.PreToolUse[1];
    const handler = group.hooks[0];
    assert.equal(group.matcher, app === "claude" ? "Bash|PowerShell" : "Bash");
    if (app === "claude") {
      assert.deepEqual(handler.args, [join(home, appDir, "work-machine-hooks", "local-hook.mjs")]);
    } else {
      assert.match(handler.command, /^node ".*test home.*local-hook\.mjs"$/);
    }
    const backups = () => fs.readdirSync(dirname(settings)).filter((name) => name.startsWith(file + ".bak-"));
    assert.equal(backups().length, 1);
    assert.equal(fs.readFileSync(join(dirname(settings), backups()[0]), "utf8"), original);
    assert.equal(fs.lstatSync(skill).isFile(), true);
    assert.deepEqual(result(run("medium", app, "--apply")).settings.add, []);
    assert.equal(backups().length, 1);
    assert.equal(result(run("medium", app, "--rehearse")).samplesChecked, 2);
    assert.equal(fs.readFileSync(settings, "utf8"), installed);
  });
}

test("tier upgrades keep opt-ins off, even if a tier attempts to select one", (t) => {
  const { home, run, manifest, save, write } = fixture(t);
  manifest.items["external-skill"] = { ...manifest.items["local-skill"], source: "external-skill" };
  write("external-skill/SKILL.md", "Opt-in fixture.");
  save();
  assert.deepEqual(result(run("small", "claude", "--apply")).items.map(({ id }) => id), ["local-skill"]);
  assert.deepEqual(result(run("medium", "claude", "--apply")).items.map(({ id }) => id), ["local-skill", "local-hook"]);
  assert.equal(fs.existsSync(join(home, ".claude", "skills", "external-skill")), false);
  manifest.tiers.medium.push("external-skill");
  save();
  assert.match(run("medium", "claude", "--apply").stderr, /opt-in.*external-skill/);
});

test("Cursor rehearses and applies tiers with only their skills", (t) => {
  const { home, run } = fixture(t);
  const rehearsal = result(run("medium", "cursor", "--rehearse"));
  assert.equal(rehearsal.hooksSkipped, "Cursor: hooks skipped, not supported");
  assert.equal(rehearsal.samplesChecked, 0);
  const applied = result(run("medium", "cursor", "--apply"));
  assert.deepEqual(applied.items.map(({ id }) => id), ["local-skill"]);
  assert.deepEqual(applied.totals, { standingTokens: 4, onUseTokens: 10 });
  assert.equal(applied.settings, null);
  assert.equal(fs.lstatSync(join(home, ".cursor", "skills", "local-skill", "SKILL.md")).isFile(), true);
  assert.deepEqual(fs.readdirSync(join(home, ".cursor")), ["skills"]);
  assert.equal(result(run("small", "cursor", "--rehearse")).hooksSkipped, undefined);
});

test("apply preserves an existing skill with different contents", (t) => {
  const { home, run, write } = fixture(t);
  const skill = ".claude/skills/local-skill/SKILL.md";
  write(join("test home", skill), "A user's own content.");
  assert.match(run("medium", "claude", "--apply").stderr, /already exists with different content/);
  assert.equal(fs.readFileSync(join(home, skill), "utf8"), "A user's own content.");
  assert.equal(fs.existsSync(join(home, ".claude", "settings.json")), false);
});

test("rehearsal fails if a copied hook allows a deny sample", (t) => {
  const { manifest, run, write } = fixture(t);
  write(manifest.items["local-hook"].source, "// Exits silently for all inputs.\n");
  assert.match(run("medium", "codex", "--rehearse").stderr, /sample 2.*expected deny/);
});
