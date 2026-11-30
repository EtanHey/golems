import { afterEach, expect, test } from "bun:test";
import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import { existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, readlinkSync, realpathSync, renameSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { GEMINI_SKILLS_ROOT, SKILL_ROOTS } from "./repoint-skills.mjs";

const script = path.join(path.dirname(fileURLToPath(import.meta.url)), "repoint-skills.mjs");
const dirs = [];
afterEach(() => dirs.splice(0).forEach((d) => rmSync(d, { recursive: true, force: true })));

// A fake HOME shaped like the M1: skills linked into a stale ~/.golems/skills copy.
function fixture() {
  const home = realpathSync(mkdtempSync(path.join(tmpdir(), "repoint-home-")));
  dirs.push(home);
  const source = path.join(home, "Gits", "golems", "skills", "golem-powers");
  const stale = path.join(home, ".golems", "skills");
  for (const name of ["pr-loop", "orc", "eli5"]) mkdirSync(path.join(source, name), { recursive: true });
  for (const name of ["pr-loop", "orc", "retired-skill"]) mkdirSync(path.join(stale, name), { recursive: true });
  const claude = path.join(home, ".claude", "skills");
  const agents = path.join(home, ".agents", "skills");
  const codex = path.join(home, ".codex", "skills");
  for (const root of [claude, agents, codex]) mkdirSync(root, { recursive: true });
  symlinkSync(path.join(stale, "pr-loop"), path.join(claude, "pr-loop"));        // stale -> repoint
  symlinkSync(path.join(stale, "retired-skill"), path.join(claude, "retired"));  // stale, no source -> other
  symlinkSync(path.join(source, "eli5"), path.join(claude, "eli5"));             // already right -> ok
  symlinkSync(path.join(stale, "gone"), path.join(claude, "dangling"));      // dangling -> removed
  mkdirSync(path.join(claude, "local-copy"));                                    // real dir -> other
  mkdirSync(path.join(home, "Gits", "other-repo", "skills", "orc"), { recursive: true });
  symlinkSync(path.join(home, "Gits", "other-repo", "skills", "orc"), path.join(claude, "other-orc")); // same name, not stale -> other
  symlinkSync(path.join(stale, "orc"), path.join(agents, "orc"));                // stale -> repoint
  symlinkSync(path.join(agents, "orc"), path.join(codex, "orc"));                // chains via agents -> ok after
  return { home, source, claude, agents, codex };
}

function run(fx, ...args) {
  const r = spawnSync("bun", [script, "--source", fx.source, ...args], {
    encoding: "utf8", env: { ...process.env, HOME: fx.home },
  });
  return { status: r.status, out: `${r.stdout}${r.stderr}` };
}

test("dry-run is the default: it reports per-root counts and changes nothing", () => {
  const fx = fixture();
  const r = run(fx);
  expect(r.status).toBe(0);
  expect(r.out).toContain("dry-run");
  expect(r.out).toMatch(/\.claude\/skills: ok=1 repoint=1 dangling=1 other=3/);
  expect(r.out).toMatch(/\.agents\/skills: ok=0 repoint=1 dangling=0 other=0/);
  expect(readlinkSync(path.join(fx.claude, "pr-loop"))).toContain(".golems");
  expect(lstatSync(path.join(fx.claude, "dangling")).isSymbolicLink()).toBe(true);
});

test("--apply repoints stale links at the clone, drops dangling ones, leaves the rest", () => {
  const fx = fixture();
  expect(run(fx, "--apply").status).toBe(0);
  expect(readlinkSync(path.join(fx.claude, "pr-loop"))).toBe(path.join(fx.source, "pr-loop"));
  expect(readlinkSync(path.join(fx.agents, "orc"))).toBe(path.join(fx.source, "orc"));
  expect(existsSync(path.join(fx.claude, "dangling"))).toBe(false);
  expect(() => lstatSync(path.join(fx.claude, "dangling"))).toThrow();
  expect(readlinkSync(path.join(fx.claude, "retired"))).toContain("retired-skill");
  expect(lstatSync(path.join(fx.claude, "local-copy")).isDirectory()).toBe(true);
  expect(realpathSync(path.join(fx.codex, "orc"))).toBe(path.join(fx.source, "orc"));

  const again = run(fx);
  expect(again.out).toMatch(/\.claude\/skills: ok=2 repoint=0 dangling=0 other=3/);
  expect(readlinkSync(path.join(fx.claude, "other-orc"))).toContain("other-repo");
  expect(again.out).toMatch(/\.codex\/skills: ok=1 repoint=0 dangling=0 other=0/);
});

test("refuses a --source that is not a golem-powers skills directory", () => {
  const fx = fixture();
  const r = spawnSync("bun", [script, "--source", path.join(fx.home, "nowhere")], {
    encoding: "utf8", env: { ...process.env, HOME: fx.home },
  });
  expect(r.status).not.toBe(0);
  expect(`${r.stdout}${r.stderr}`).toContain("not a golem-powers skills directory");
});

test("a DANGLING link whose name exists in the clone is repointed, never deleted (the MBP collab-monitor shape)", () => {
  // r7 on #232: ~/.agents/skills/collab-monitor pointed into a deleted worktree
  // (golems.wt/collab-monitor-skill/...), and ~/.codex/skills/collab-monitor chains
  // through it. Deleting it would remove the skill; the clone has it, so repoint.
  const fx = fixture();
  mkdirSync(path.join(fx.source, "collab-monitor"));
  const gone = path.join(fx.home, "Gits", "golems.wt", "collab-monitor-skill", "skills", "golem-powers", "collab-monitor");
  symlinkSync(gone, path.join(fx.agents, "collab-monitor"));
  symlinkSync(path.join(fx.agents, "collab-monitor"), path.join(fx.codex, "collab-monitor"));
  symlinkSync(path.join(fx.source, "railway"), path.join(fx.agents, "railway")); // retired: no source -> removed

  const dry = run(fx);
  expect(dry.out).toMatch(/\.agents\/skills: ok=0 repoint=2 dangling=1 other=0/);

  expect(run(fx, "--apply").status).toBe(0);
  expect(readlinkSync(path.join(fx.agents, "collab-monitor"))).toBe(path.join(fx.source, "collab-monitor"));
  expect(realpathSync(path.join(fx.codex, "collab-monitor"))).toBe(path.join(fx.source, "collab-monitor"));
  expect(() => lstatSync(path.join(fx.agents, "railway"))).toThrow();
});

test("the managed Gemini root is ~/.gemini/config/skills, not ~/.gemini/antigravity/skills", () => {
  // #277: the Gemini CLI loads global skills from ~/.gemini/config/skills only.
  expect(GEMINI_SKILLS_ROOT).toBe(".gemini/config/skills");
  expect(SKILL_ROOTS).toContain(".gemini/config/skills");
  expect(SKILL_ROOTS.some((root) => root.includes("antigravity"))).toBe(false);
});

test("~/.gemini/antigravity/skills is not walked and nothing there is deleted", () => {
  const fx = fixture();
  const legacy = path.join(fx.home, ".gemini", "antigravity", "skills");
  mkdirSync(legacy, { recursive: true });
  symlinkSync(path.join(fx.home, "gone", "y"), path.join(legacy, "no-such-skill")); // dangling, would be removed if managed
  const r = run(fx, "--apply");
  expect(r.status).toBe(0);
  expect(r.out).not.toMatch(/antigravity/);
  expect(lstatSync(path.join(legacy, "no-such-skill")).isSymbolicLink()).toBe(true);
});

test("the Gemini root ~/.gemini/config/skills is walked with the same rules", () => {
  // #269/#277: the Gemini CLI reads a fourth skill root.
  const fx = fixture();
  const gemini = path.join(fx.home, ".gemini", "config", "skills");
  mkdirSync(gemini, { recursive: true });
  const gone = path.join(fx.home, "Gits", "golems.wt", "dead", "skills", "golem-powers", "pr-loop");
  symlinkSync(gone, path.join(gemini, "pr-loop"));                                  // dangling, name in source -> repoint
  symlinkSync(path.join(fx.source, "gone"), path.join(gemini, "no-such-skill")); // dangling, no source -> removed
  symlinkSync(path.join(fx.source, "eli5"), path.join(gemini, "eli5"));             // already right -> ok

  const dry = run(fx);
  expect(dry.status).toBe(0);
  expect(dry.out).toMatch(/\.gemini\/config\/skills: ok=1 repoint=1 dangling=1 other=0/);

  expect(run(fx, "--apply").status).toBe(0);
  expect(readlinkSync(path.join(gemini, "pr-loop"))).toBe(path.join(fx.source, "pr-loop"));
  expect(() => lstatSync(path.join(gemini, "no-such-skill"))).toThrow();
  expect(run(fx).out).toMatch(/\.gemini\/config\/skills: ok=2 repoint=0 dangling=0 other=0/);
});

test("a missing root is skipped with a one-line note, not an error", () => {
  const fx = fixture(); // no ~/.gemini/config/skills
  rmSync(fx.codex, { recursive: true, force: true });
  const r = run(fx, "--apply");
  expect(r.status).toBe(0);
  expect(r.out).toMatch(/^~\/\.gemini\/config\/skills: skipped \(missing\)$/m);
  expect(r.out).toMatch(/^~\/\.codex\/skills: skipped \(missing\)$/m);
  expect(existsSync(path.join(fx.home, ".gemini"))).toBe(false);
  expect(r.out).toMatch(/\.claude\/skills: ok=1 repoint=1 dangling=1 other=3/);
});

// #272/#277: --link-missing mirrors golems links from ~/.agents/skills into the Gemini root.
function geminiFixture() {
  const fx = fixture();
  for (const name of ["pr-loop", "orc", "eli5"]) writeFileSync(path.join(fx.source, name, "SKILL.md"), `# ${name}\n`);
  symlinkSync(path.join(fx.source, "pr-loop"), path.join(fx.agents, "pr-loop"));
  symlinkSync(path.join(fx.source, "eli5"), path.join(fx.agents, "eli5"));
  const gemini = path.join(fx.home, ".gemini", "config", "skills");
  mkdirSync(gemini, { recursive: true });
  return { ...fx, gemini };
}

test("--link-missing links a golems skill that ~/.agents/skills has and ~/.gemini/config/skills lacks", () => {
  const fx = geminiFixture();
  const dry = run(fx, "--link-missing");
  expect(dry.status).toBe(0);
  expect(dry.out).toMatch(/linked=3/); // pr-loop, eli5, and orc (a stale link the walk repoints)
  expect(() => lstatSync(path.join(fx.gemini, "pr-loop"))).toThrow();

  const r = run(fx, "--link-missing", "--apply");
  expect(r.status).toBe(0);
  expect(r.out).toMatch(/linked=3/);
  expect(readlinkSync(path.join(fx.gemini, "pr-loop"))).toBe("../../../.agents/skills/pr-loop");
  expect(realpathSync(path.join(fx.gemini, "pr-loop"))).toBe(path.join(fx.source, "pr-loop"));
  expect(readlinkSync(path.join(fx.gemini, "eli5"))).toBe("../../../.agents/skills/eli5");
  expect(realpathSync(path.join(fx.gemini, "orc"))).toBe(path.join(fx.source, "orc"));
  expect(run(fx, "--link-missing").out).toMatch(/linked=0/);
});

test("--link-missing never overwrites an existing Gemini entry", () => {
  const fx = geminiFixture();
  mkdirSync(path.join(fx.home, "elsewhere", "pr-loop"), { recursive: true });
  symlinkSync(path.join(fx.home, "elsewhere", "pr-loop"), path.join(fx.gemini, "pr-loop"));
  mkdirSync(path.join(fx.gemini, "eli5"));
  const r = run(fx, "--link-missing", "--apply");
  expect(r.status).toBe(0);
  expect(r.out).toMatch(/linked=1/); // only orc; pr-loop and eli5 already have entries
  expect(readlinkSync(path.join(fx.gemini, "pr-loop"))).toBe(path.join(fx.home, "elsewhere", "pr-loop"));
  expect(lstatSync(path.join(fx.gemini, "eli5")).isDirectory()).toBe(true);
});

test("--link-missing does not mirror a non-golems entry in ~/.agents/skills", () => {
  const fx = geminiFixture();
  const foreign = path.join(fx.home, "Gits", "other-repo", "skills", "foreign");
  mkdirSync(foreign, { recursive: true });
  writeFileSync(path.join(foreign, "SKILL.md"), "# foreign\n");
  symlinkSync(foreign, path.join(fx.agents, "foreign"));
  const r = run(fx, "--link-missing", "--apply");
  expect(r.status).toBe(0);
  expect(r.out).toMatch(/linked=3/);
  expect(() => lstatSync(path.join(fx.gemini, "foreign"))).toThrow();
});

test("--link-missing skips entirely when ~/.gemini/config does not exist", () => {
  const fx = geminiFixture();
  rmSync(path.join(fx.home, ".gemini", "config"), { recursive: true, force: true });
  mkdirSync(path.join(fx.home, ".gemini", "antigravity"), { recursive: true }); // does not count
  const r = run(fx, "--link-missing", "--apply");
  expect(r.status).toBe(0);
  expect(r.out).toMatch(/^~\/\.gemini\/config: link-missing skipped \(missing\)$/m);
  expect(r.out).not.toMatch(/linked=/);
  expect(existsSync(path.join(fx.home, ".gemini", "config"))).toBe(false);
  expect(existsSync(path.join(fx.home, ".gemini", "antigravity", "skills"))).toBe(false);
});

// Vendor fan-out is separate from the broad legacy-link cleanup.
function vendorFixture() {
  const fx = fixture();
  const vendor = path.join(path.dirname(fx.source), "vendor");
  const text = "---\nname: emil-design-eng\ndescription: Design UI.\n---\n";
  const file = "anthropic/emil-design-eng/SKILL.md";
  mkdirSync(path.dirname(path.join(vendor, file)), { recursive: true });
  writeFileSync(path.join(vendor, file), text);
  const manifest = { schema: 1, providers: ["claude", "codex"], skills: [{ name: "emil-design-eng", path: "anthropic/emil-design-eng" }],
    files: { [file]: createHash("sha256").update(text).digest("hex") } };
  writeFileSync(path.join(vendor, "manifest.json"), JSON.stringify(manifest));
  return { ...fx, vendor, manifest, file };
}

test("vendor dry-run verifies bytes without creating any installed skill", () => {
  const fx = vendorFixture();
  const r = run(fx, "--vendor-skills");
  expect(r.status).toBe(0);
  expect(r.out).toContain("emil-design-eng");
  expect(existsSync(path.join(fx.codex, "emil-design-eng"))).toBe(false);
  expect(existsSync(path.join(fx.home, ".golems/vendor"))).toBe(false);
});

test("vendor apply is durable, single-source, idempotent and Claude/Codex only", () => {
  const fx = vendorFixture();
  expect(run(fx, "--vendor-skills", "--apply").status).toBe(0);
  const target = realpathSync(path.join(fx.codex, "emil-design-eng"));
  expect(target).toContain(path.join(fx.home, ".golems/vendor"));
  expect(realpathSync(path.join(fx.claude, "emil-design-eng"))).toBe(target);
  expect(existsSync(path.join(fx.agents, "emil-design-eng"))).toBe(false);
  expect(existsSync(path.join(fx.home, ".cursor/skills/emil-design-eng"))).toBe(false);
  expect(existsSync(path.join(fx.home, ".gemini"))).toBe(false);
  expect(lstatSync(path.join(fx.claude, "dangling")).isSymbolicLink()).toBe(true);
  expect(run(fx, "--vendor-skills", "--apply").status).toBe(0);
  rmSync(fx.vendor, { recursive: true });
  expect(existsSync(path.join(target, "SKILL.md"))).toBe(true);
});

test("vendor conflicts and tampered source fail before any link or copy is installed", () => {
  const fx = vendorFixture();
  mkdirSync(path.join(fx.codex, "emil-design-eng"));
  expect(run(fx, "--vendor-skills", "--apply").status).not.toBe(0);
  expect(existsSync(path.join(fx.claude, "emil-design-eng"))).toBe(false);
  expect(existsSync(path.join(fx.home, ".golems/vendor"))).toBe(false);
  rmSync(path.join(fx.codex, "emil-design-eng"), { recursive: true });
  writeFileSync(path.join(fx.vendor, fx.file), "unreviewed change");
  expect(run(fx, "--vendor-skills", "--apply").status).not.toBe(0);
  expect(existsSync(path.join(fx.claude, "emil-design-eng"))).toBe(false);
});

test("adding Cursor later is one provider-list edit", () => {
  const fx = vendorFixture();
  expect(run(fx, "--vendor-skills", "--apply").status).toBe(0);
  fx.manifest.providers.push("cursor");
  writeFileSync(path.join(fx.vendor, "manifest.json"), JSON.stringify(fx.manifest));
  expect(run(fx, "--vendor-skills", "--apply").status).toBe(0);
  expect(existsSync(path.join(fx.home, ".cursor/skills/emil-design-eng/SKILL.md"))).toBe(true);
  expect(run(fx, "--vendor-skills", "--apply").status).toBe(0);
});

test("upstream drift is distinct from a query error", async () => {
  const { checkUpstream } = await import("./vendor-skills.mjs");
  const commit = "a".repeat(40);
  const manifest = { upstreams: [{ url: "https://example.test/skills.git", ref: "refs/heads/main", commit }] };
  expect(checkUpstream(manifest, () => commit)[0].drift).toBe(false);
  expect(checkUpstream(manifest, () => "b".repeat(40))[0].drift).toBe(true);
  expect(() => checkUpstream(manifest, () => { throw new Error("offline"); })).toThrow("offline");
  expect(() => checkUpstream(manifest, () => "bad response")).toThrow("invalid upstream response");
});

test("Claude keeps its official frontend-design plugin; vendor frontend is Codex/Cursor only", () => {
  const fx = vendorFixture();
  const text = "---\nname: frontend-design\ndescription: Design.\n---\n";
  const file = "anthropic/frontend-design/SKILL.md";
  mkdirSync(path.dirname(path.join(fx.vendor, file)), { recursive: true });
  writeFileSync(path.join(fx.vendor, file), text);
  fx.manifest.files[file] = createHash("sha256").update(text).digest("hex");
  fx.manifest.providers.push("cursor");
  fx.manifest.skills.push({ name: "frontend-design", path: "anthropic/frontend-design", providers: ["codex", "cursor"] });
  writeFileSync(path.join(fx.vendor, "manifest.json"), JSON.stringify(fx.manifest));
  expect(run(fx, "--vendor-skills", "--apply").status).toBe(0);
  expect(existsSync(path.join(fx.claude, "frontend-design"))).toBe(false);
  expect(existsSync(path.join(fx.codex, "frontend-design/SKILL.md"))).toBe(true);
  expect(existsSync(path.join(fx.home, ".cursor/skills/frontend-design/SKILL.md"))).toBe(true);
});

test("updater dry-run is inert, apply proposes pinned bytes, and mismatched SHA refuses", async () => {
  const { refreshVendor } = await import("./refresh-vendor.mjs");
  const fx = vendorFixture(), commit = "a".repeat(40), old = "b".repeat(40);
  fx.manifest.upstreams = [{ url: "https://example.test/skills.git", commit: old }];
  writeFileSync(path.join(fx.vendor, "manifest.json"), JSON.stringify(fx.manifest));
  writeFileSync(path.join(fx.vendor, "VENDOR.md"), old);
  const clone = path.join(fx.home, "reviewed"), text = "reviewed new instructions";
  mkdirSync(path.join(clone, "skills/emil-design-eng"), { recursive: true });
  writeFileSync(path.join(clone, "skills/emil-design-eng/SKILL.md"), text);
  const git = (_, args) => ({ status: 0, stdout: args.includes("rev-parse") ? commit : "" });
  const options = { vendor: fx.vendor, clones: [clone], expected: [commit], git };
  const before = readFileSync(path.join(fx.vendor, fx.file), "utf8");
  expect(refreshVendor(options).apply).toBe(false);
  expect(readFileSync(path.join(fx.vendor, fx.file), "utf8")).toBe(before);
  expect(() => refreshVendor({ ...options, expected: [old], apply: true })).toThrow("expected SHA");
  refreshVendor({ ...options, apply: true });
  const root = fx.vendor;
  expect(readFileSync(path.join(root, fx.file), "utf8")).toBe(text);
  expect(readFileSync(path.join(root, "VENDOR.md"), "utf8")).toBe(commit);
  expect(run(fx, "--vendor-skills", "--apply").status).toBe(0);
  expect(readFileSync(path.join(fx.codex, "emil-design-eng/SKILL.md"), "utf8")).toBe(text);
  expect(refreshVendor({ ...options, apply: true }).changed).toBe(false);
  const manifest = JSON.parse(readFileSync(path.join(fx.vendor, "manifest.json")));
  manifest.providers.push("cursor");
  writeFileSync(path.join(fx.vendor, "manifest.json"), JSON.stringify(manifest));
  expect(run(fx, "--vendor-skills", "--apply").status).toBe(0);
  expect(readFileSync(path.join(fx.home, ".cursor/skills/emil-design-eng/SKILL.md"), "utf8")).toBe(text);
});

test("a Codex root symlink into agents refuses before writes, preventing Gemini exposure", () => {
  const fx = vendorFixture();
  rmSync(fx.codex, { recursive: true });
  symlinkSync(fx.agents, fx.codex);
  const r = run(fx, "--vendor-skills", "--apply");
  expect(r.status).not.toBe(0);
  expect(r.out).toContain("vendor root is symlinked");
  expect(existsSync(path.join(fx.claude, "emil-design-eng"))).toBe(false);
  expect(existsSync(path.join(fx.agents, "emil-design-eng"))).toBe(false);
});

test("scheduled updater reuses its leased bot branch and never auto-merges", () => {
  const workflow = readFileSync(new URL("../../../../.github/workflows/design-skill-updates.yml", import.meta.url), "utf8");
  expect(workflow).toContain("schedule:");
  expect(workflow).toContain("workflow_dispatch:");
  expect(workflow).toContain("refresh-vendor.mjs");
  expect(workflow).toContain("gh pr create");
  expect(workflow).toContain('branch="auto/design-skills"');
  expect(workflow).toContain("--state open");
  expect(workflow).toContain('--force-with-lease=refs/heads/$branch:$remote');
  expect(workflow).toContain("gh pr edit");
  expect(workflow).not.toMatch(/gh pr merge|--auto|--force(?:\s|["'])|pull_request_target/);
  expect(workflow).toContain("persist-credentials: false");
  expect(workflow).toContain("review-before-merge");
});


test("pin bump repoints owned links, preserves old payload and preflights foreign conflicts", () => {
  const fx = vendorFixture();
  expect(run(fx, "--vendor-skills", "--apply").status).toBe(0);
  const entry = path.join(fx.claude, "emil-design-eng"), oldTarget = realpathSync(entry);
  const oldBytes = readFileSync(path.join(oldTarget, "SKILL.md"), "utf8");
  const refresh = (text) => {
    writeFileSync(path.join(fx.vendor, fx.file), text);
    fx.manifest.files[fx.file] = createHash("sha256").update(text).digest("hex");
    writeFileSync(path.join(fx.vendor, "manifest.json"), JSON.stringify(fx.manifest));
  };
  refresh(oldBytes + "refreshed payload\n");
  expect(run(fx, "--vendor-skills").status).toBe(0);
  expect(realpathSync(entry)).toBe(oldTarget);
  expect(run(fx, "--vendor-skills", "--apply").status).toBe(0);
  const newTarget = realpathSync(entry);
  expect(newTarget).not.toBe(oldTarget);
  expect(realpathSync(path.join(fx.codex, "emil-design-eng"))).toBe(newTarget);
  expect(readFileSync(path.join(newTarget, "SKILL.md"), "utf8")).toBe(oldBytes + "refreshed payload\n");
  expect(readFileSync(path.join(oldTarget, "SKILL.md"), "utf8")).toBe(oldBytes);
  rmSync(path.join(fx.codex, "emil-design-eng"));
  mkdirSync(path.join(fx.codex, "emil-design-eng"));
  refresh(oldBytes + "third pin\n");
  expect(run(fx, "--vendor-skills", "--apply").status).not.toBe(0);
  expect(realpathSync(entry)).toBe(newTarget);
  expect(lstatSync(path.join(fx.codex, "emil-design-eng")).isDirectory()).toBe(true);
});

test("a HOME alias remains idempotent", () => {
  const fx = vendorFixture(), alias = path.join(fx.home, "alias");
  symlinkSync(fx.home, alias);
  const aliased = { ...fx, home: alias };
  expect(run(aliased, "--vendor-skills", "--apply").status).toBe(0);
  const entry = path.join(fx.claude, "emil-design-eng"), target = realpathSync(entry);
  rmSync(entry);
  symlinkSync(path.join(alias, path.relative(fx.home, target)), entry);
  expect(run(aliased, "--vendor-skills", "--apply").status).toBe(0);
});

function refreshFixture() {
  const fx = vendorFixture(), clones = [path.join(fx.home, "anthropic"), path.join(fx.home, "emil")];
  const expected = ["a".repeat(40), "b".repeat(40)];
  const text = readFileSync(path.join(fx.vendor, fx.file), "utf8");
  for (const [i, name] of ["emil-design-eng", "animate"].entries()) {
    mkdirSync(path.join(clones[i], "skills", name), { recursive: true });
    writeFileSync(path.join(clones[i], "skills", name, "SKILL.md"), text);
  }
  writeFileSync(path.join(clones[1], "LICENSE"), "MIT original");
  fx.manifest.skills.push({ name: "animate", path: "emilkowalski/animate" });
  for (const [file, bytes] of [["emilkowalski/animate/SKILL.md", text], ["emilkowalski/animate/LICENSE", "MIT original"]]) {
    mkdirSync(path.dirname(path.join(fx.vendor, file)), { recursive: true });
    writeFileSync(path.join(fx.vendor, file), bytes);
    fx.manifest.files[file] = createHash("sha256").update(bytes).digest("hex");
  }
  fx.manifest.upstreams = expected.map((_, i) => ({ url: `https://example.test/${i}`, commit: String(i + 1).repeat(40) }));
  writeFileSync(path.join(fx.vendor, "manifest.json"), JSON.stringify(fx.manifest));
  writeFileSync(path.join(fx.vendor, "VENDOR.md"), fx.manifest.upstreams.map((u) => u.commit).join("\n"));
  const git = (_, args) => ({ status: 0, stdout: args.includes("rev-parse") ? expected[clones.indexOf(args[1])] : "" });
  return { ...fx, clones, expected, git };
}

function interruptedVendor(fx, operation) {
  return spawnSync("node", ["--input-type=module", "-e", `
    import fs from 'node:fs';
    import { syncBuiltinESMExports } from 'node:module';
    const fx = JSON.parse(fs.readFileSync(0, 'utf8'));
    const operation = ${JSON.stringify(operation)};
    const primitive = operation === 'manifest' ? 'renameSync' : operation;
    const original = fs[primitive];
    fs[primitive] = (...args) => {
      if (operation === 'symlinkSync') throw new Error('injected before symlinkSync');
      if (operation === 'manifest' && args[1] !== fx.vendor + '/manifest.json') return original(...args);
      if (operation !== 'manifest') original(...args);
      process.kill(process.pid, 'SIGKILL');
    };
    syncBuiltinESMExports();
    const { refreshVendor } = await import(${JSON.stringify(new URL("./refresh-vendor.mjs", import.meta.url).href)});
    const { installVendorSkills } = await import(${JSON.stringify(new URL("./vendor-skills.mjs", import.meta.url).href)});
    if (operation !== 'symlinkSync') refreshVendor({ ...fx, apply: true,
      git: (_, args) => ({ status: 0, stdout: args.includes('rev-parse') ? fx.expected[fx.clones.indexOf(args[1])] : '' }) });
    else installVendorSkills({ ...fx, apply: true });
  `], { input: JSON.stringify(fx), encoding: "utf8" });
}

test("successive refreshes keep one flat payload and stage modifications instead of additions", async () => {
  const fx = refreshFixture(), { refreshVendor } = await import("./refresh-vendor.mjs");
  writeFileSync(path.join(fx.vendor, ".gitignore"), readFileSync(new URL("../../../vendor/.gitignore", import.meta.url)));
  const git = (...args) => {
    const result = spawnSync("git", ["-C", fx.vendor, ...args], { encoding: "utf8" });
    expect(result.status).toBe(0);
    return result.stdout.trim();
  };
  git("init"); git("add", ".");
  git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", "commit", "-m", "baseline");
  const tracked = git("ls-files");
  for (const text of ["first edit", "second edit", "third edit"]) {
    writeFileSync(path.join(fx.clones[0], "skills/emil-design-eng/SKILL.md"), text);
    refreshVendor({ ...fx, apply: true });
    git("add", ".");
    expect(git("ls-files")).toBe(tracked);
    expect(git("diff", "--cached", "--name-status").split("\n").every(line => line.startsWith("M\t"))).toBe(true);
    expect(readFileSync(path.join(fx.vendor, fx.file), "utf8")).toBe(text);
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", "commit", "-m", text);
  }
  writeFileSync(path.join(fx.clones[0], "skills/emil-design-eng/SKILL.md"), "killed edit");
  expect(interruptedVendor(fx, "cpSync").signal).toBe("SIGKILL");
  expect(readdirSync(path.dirname(path.join(fx.vendor, fx.file))).some(name => name.startsWith(".golems-vendor-"))).toBe(true);
  git("add", ".");
  expect(git("ls-files")).toBe(tracked);
  expect(git("status", "--porcelain", "--untracked-files=all")).toBe("");
});

for (const operation of ["cpSync", "renameSync", "manifest"]) test(`interrupted flat refresh at ${operation} is hash-gated and retryable`, async () => {
  const fx = refreshFixture();
  const { refreshVendor } = await import("./refresh-vendor.mjs");
  const manifestBefore = readFileSync(path.join(fx.vendor, "manifest.json"), "utf8");
  expect(run(fx, "--vendor-skills", "--apply").status).toBe(0);
  const entry = path.join(fx.codex, "emil-design-eng"), target = realpathSync(entry);
  const oldBytes = readFileSync(path.join(entry, "SKILL.md"), "utf8");
  for (const clone of fx.clones) writeFileSync(path.join(clone, "skills", clone === fx.clones[0] ? "emil-design-eng" : "animate", "SKILL.md"), "updated payload");
  const result = interruptedVendor(fx, operation);
  expect(result.signal).toBe("SIGKILL");
  expect(readFileSync(path.join(fx.vendor, "manifest.json"), "utf8")).toBe(manifestBefore);
  expect(realpathSync(entry)).toBe(target);
  expect(readFileSync(path.join(entry, "SKILL.md"), "utf8")).toBe(oldBytes);
  const install = run(fx, "--vendor-skills", "--apply");
  if (operation === "cpSync") expect(install.status).toBe(0);
  else { expect(install.status).not.toBe(0); expect(install.out).toContain("vendor hash/type drift"); }
  refreshVendor({ ...fx, apply: true });
  expect(readFileSync(path.join(fx.vendor, fx.file), "utf8")).toBe("updated payload");
  expect(run(fx, "--vendor-skills", "--apply").status).toBe(0);
  expect(readFileSync(path.join(entry, "SKILL.md"), "utf8")).toBe("updated payload");
});

test("interrupted link promotion keeps old links resolving and retry promotes complete snapshots", () => {
  const fx = vendorFixture();
  expect(run(fx, "--vendor-skills", "--apply").status).toBe(0);
  const entry = path.join(fx.claude, "emil-design-eng"), target = realpathSync(entry);
  writeFileSync(path.join(fx.vendor, fx.file), "new generation");
  fx.manifest.files[fx.file] = createHash("sha256").update("new generation").digest("hex");
  writeFileSync(path.join(fx.vendor, "manifest.json"), JSON.stringify(fx.manifest));
  const result = interruptedVendor(fx, "symlinkSync");
  expect(result.stderr).toContain("injected before symlinkSync");
  expect(realpathSync(entry)).toBe(target);
  expect(run(fx, "--vendor-skills", "--apply").status).toBe(0);
  expect(realpathSync(entry)).not.toBe(target);
  expect(readFileSync(path.join(entry, "SKILL.md"), "utf8")).toBe("new generation");
});

for (const shape of ["skill-directory", "skill-file", "root-license"]) {
  test(`copier refuses a symlinked ${shape} before changing vendor data`, async () => {
    const { refreshVendor } = await import("./refresh-vendor.mjs");
    const fx = refreshFixture();
    writeFileSync(path.join(fx.clones[0], "skills/emil-design-eng/SKILL.md"), "must not be copied on failure");
    const originalPayload = readFileSync(path.join(fx.vendor, fx.file), "utf8");
    const victim = shape === "root-license" ? path.join(fx.clones[1], "LICENSE") : path.join(fx.clones[0], "skills/emil-design-eng", ...(shape === "skill-file" ? ["SKILL.md"] : []));
    const target = victim + ".original";
    renameSync(victim, target);
    symlinkSync(target, victim);
    const before = readFileSync(path.join(fx.vendor, "manifest.json"), "utf8");
    expect(() => refreshVendor({ ...fx, apply: true })).toThrow("upstream type");
    expect(readFileSync(path.join(fx.vendor, fx.file), "utf8")).toBe(originalPayload);
    expect(readFileSync(path.join(fx.vendor, "manifest.json"), "utf8")).toBe(before);
  });
}

test("upstream-only commits with identical payload hashes leave every pin unchanged", async () => {
  const { refreshVendor } = await import("./refresh-vendor.mjs");
  const fx = refreshFixture();
  const manifest = readFileSync(path.join(fx.vendor, "manifest.json"), "utf8"), pins = readFileSync(path.join(fx.vendor, "VENDOR.md"), "utf8");
  expect(refreshVendor({ ...fx, apply: true }).changed).toBe(false);
  expect(readFileSync(path.join(fx.vendor, "manifest.json"), "utf8")).toBe(manifest);
  expect(readFileSync(path.join(fx.vendor, "VENDOR.md"), "utf8")).toBe(pins);
});

test("propose schedule needs opt-in; explicit master dispatch bypasses that opt-in", () => {
  const workflow = readFileSync(new URL("../../../../.github/workflows/design-skill-updates.yml", import.meta.url), "utf8");
  const expression = workflow.match(/^    if: (.+)$/m)[1];
  const permits = new Function("github", "vars", `return (${expression});`);
  const github = (event_name, ref = "refs/heads/master") => ({ event_name, ref });
  expect(Boolean(permits(github("schedule"), {}))).toBe(false);
  expect(Boolean(permits(github("schedule"), { DESIGN_SKILL_UPDATES: "false" }))).toBe(false);
  expect(Boolean(permits(github("schedule"), { DESIGN_SKILL_UPDATES: "true" }))).toBe(true);
  expect(Boolean(permits(github("workflow_dispatch"), {}))).toBe(true);
  expect(Boolean(permits(github("pull_request"), { DESIGN_SKILL_UPDATES: "true" }))).toBe(false);
  expect(Boolean(permits(github("workflow_dispatch", "refs/heads/topic"), {}))).toBe(false);
  expect(workflow.slice(workflow.indexOf("  propose:"))).toMatch(/^      group: design-skill-updates$/m);
});

test("bot PR instructions trigger missing CI instead of asking to approve nonexistent runs", () => {
  const workflow = readFileSync(new URL("../../../../.github/workflows/design-skill-updates.yml", import.meta.url), "utf8");
  expect(workflow).not.toContain("approve\n          those runs");
  expect(workflow).toContain("do not trigger pull_request CI");
  const provenance = readFileSync(new URL("../../../vendor/VENDOR.md", import.meta.url), "utf8");
  expect(provenance).not.toContain("may require approval");
});

function officialRefreshFixture() {
  const fx = refreshFixture();
  const root = path.join(fx.clones[0], 'plugins/frontend-design');
  mkdirSync(path.join(root, '.claude-plugin'), { recursive: true });
  renameSync(path.join(fx.clones[0], 'skills'), path.join(root, 'skills'));
  fx.manifest.upstreams[0].skillsRoot = 'plugins/frontend-design/skills';
  fx.manifest.upstreams[0].pluginMetadata = 'plugins/frontend-design/.claude-plugin/plugin.json';
  fx.manifest.upstreams[0].version = '1.1.1';
  writeFileSync(path.join(root, '.claude-plugin/plugin.json'), JSON.stringify({ version: '1.1.1' }));
  writeFileSync(path.join(fx.vendor, 'manifest.json'), JSON.stringify(fx.manifest));
  return { ...fx, root };
}

for (const drift of ['hash', 'version', 'none']) {
  test(`official plugin ${drift} drift uses the existing proposal copier`, async () => {
    const { refreshVendor } = await import('./refresh-vendor.mjs');
    const fx = officialRefreshFixture();
    if (drift === 'hash') writeFileSync(path.join(fx.root, 'skills/emil-design-eng/SKILL.md'), 'new official instructions');
    if (drift === 'version') writeFileSync(path.join(fx.root, '.claude-plugin/plugin.json'), JSON.stringify({ version: '1.1.2' }));
    const before = readFileSync(path.join(fx.vendor, 'manifest.json'), 'utf8');
    expect(refreshVendor(fx).changed).toBe(drift !== 'none');
    expect(readFileSync(path.join(fx.vendor, 'manifest.json'), 'utf8')).toBe(before);
    expect(refreshVendor({ ...fx, apply: true }).changed).toBe(drift !== 'none');
    if (drift === 'hash') expect(readFileSync(path.join(fx.vendor, fx.file), 'utf8')).toBe('new official instructions');
    if (drift === 'version') expect(JSON.parse(readFileSync(path.join(fx.vendor, 'manifest.json'))).upstreams[0].version).toBe('1.1.2');
  });
}

for (const name of ["pr-loop", "foreign-only"]) {
  test(`foreign dangling ${name} survives dry-run and apply without mirroring`, () => {
    const fx = geminiFixture();
    const entry = path.join(fx.agents, name);
    if (existsSync(entry)) rmSync(entry);
    const target = path.join(fx.home, "other-tool", name);
    symlinkSync(target, entry);
    const chained = path.join(fx.codex, name);
    symlinkSync(entry, chained);
    const dry = run(fx, "--link-missing");
    expect(dry.status).toBe(0);
    expect(dry.out).toMatch(/\.agents\/skills: .*other=1/);
    expect(readlinkSync(entry)).toBe(target);
    const applied = run(fx, "--link-missing", "--apply");
    expect(applied.status).toBe(0);
    expect(readlinkSync(entry)).toBe(target);
    expect(readlinkSync(chained)).toBe(entry);
    expect(() => lstatSync(path.join(fx.gemini, name))).toThrow();
  });
}

for (const agentsState of ["already absent", "removed during apply"]) {
  test(`retired Gemini mirror is removed when agents entry is ${agentsState}`, () => {
    const fx = geminiFixture();
    expect(run(fx, "--link-missing", "--apply").status).toBe(0);
    const agentsEntry = path.join(fx.agents, "eli5");
    const mirror = path.join(fx.gemini, "eli5");
    expect(readlinkSync(mirror)).toBe("../../../.agents/skills/eli5");
    rmSync(path.join(fx.source, "eli5"), { recursive: true });
    rmSync(agentsEntry);
    if (agentsState === "removed during apply") {
      symlinkSync(path.join(fx.home, "golems.wt/dead/skills/golem-powers/eli5"), agentsEntry);
    }
    const dry = run(fx, "--link-missing");
    expect(dry.status).toBe(0);
    expect(lstatSync(mirror).isSymbolicLink()).toBe(true);
    const applied = run(fx, "--link-missing", "--apply");
    expect(applied.status).toBe(0);
    expect(applied.out.match(/^~\/\.gemini\/config\/skills:.*$/m)?.[0])
      .toBe(dry.out.match(/^~\/\.gemini\/config\/skills:.*$/m)?.[0]);
    expect(() => lstatSync(agentsEntry)).toThrow();
    expect(() => lstatSync(mirror)).toThrow();
    expect(run(fx, "--link-missing", "--apply").status).toBe(0);
  });
}

test("Gemini mirror reaching a foreign dangling target remains untouched", () => {
  const fx = geminiFixture();
  expect(run(fx, "--link-missing", "--apply").status).toBe(0);
  const entry = path.join(fx.agents, "eli5"), mirror = path.join(fx.gemini, "eli5");
  rmSync(entry);
  const foreign = path.join(fx.home, "other-tool/eli5");
  symlinkSync(foreign, entry);
  expect(run(fx, "--link-missing", "--apply").status).toBe(0);
  expect(readlinkSync(entry)).toBe(foreign);
  expect(readlinkSync(mirror)).toBe("../../../.agents/skills/eli5");
});
