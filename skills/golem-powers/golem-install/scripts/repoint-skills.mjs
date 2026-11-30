#!/usr/bin/env bun
// Repoint skill links from the stale ~/.golems/skills copy to a real golems clone (GO-5 PR-7).
//
//   bun repoint-skills.mjs --source <golems clone>/skills/golem-powers [--link-missing] [--apply]
//
// Walks ~/.claude/skills, ~/.agents/skills, ~/.codex/skills and ~/.gemini/config/skills
// (the Gemini CLI's global root, #277); a missing root is skipped with a one-line note.
// ~/.gemini/antigravity/skills is NOT read by the CLI, so it is not managed (and never touched).
// For each entry:
//   ok       a link that resolves into --source
//   repoint  a link into ~/.golems/skills/<name> whose <name> exists in --source
//   dangling a known golems link whose target is gone and whose name is not in --source (removed with --apply);
//            a known golems dangling link whose name IS in --source is a repoint (repaired, never deleted)
//   other    anything else (real dirs, links elsewhere, retired names), left alone
// Dry-run is the default; --apply rewrites repoint links and removes dangling ones.
//
// --link-missing (#272): for each --source skill (a dir with SKILL.md) whose ~/.agents/skills
// link is a golems link (ok, or a repoint that --apply fixes first) but has no
// ~/.gemini/config/skills entry, create
// ~/.gemini/config/skills/<name> -> ../../../.agents/skills/<name>. Never overwrites an
// existing entry; skipped when ~/.gemini/config is missing. Reports linked=N.
import { existsSync, lstatSync, mkdirSync, readdirSync, readFileSync, readlinkSync, realpathSync, symlinkSync, unlinkSync } from "node:fs";
import { installVendorSkills } from "./vendor-skills.mjs";
import { homedir } from "node:os";
import path from "node:path";

// AIDEV-NOTE: the Gemini CLI loads global skills from ~/.gemini/config/skills, not
// ~/.gemini/antigravity/skills (#277) -- keep the latter out of SKILL_ROOTS.
export const GEMINI_SKILLS_ROOT = ".gemini/config/skills";
export const SKILL_ROOTS = [".claude/skills", ".agents/skills", ".codex/skills", GEMINI_SKILLS_ROOT];

function parseArgs(argv) {
  const options = { apply: false, linkMissing: false, vendorSkills: false, source: null };
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--vendor-skills") options.vendorSkills = true;
    else if (argv[i] === "--apply") options.apply = true;
    else if (argv[i] === "--link-missing") options.linkMissing = true;
    else if (argv[i] === "--source" && argv[i + 1]) options.source = argv[++i];
    else throw new Error(`unknown or incomplete argument: ${argv[i]}`);
  }
  return options;
}

function classify(entry, sourceReal, staleRoot) {
  const stat = lstatSync(entry);
  if (!stat.isSymbolicLink()) return { kind: "other" };
  const target = path.resolve(path.dirname(entry), readlinkSync(entry));
  if (!existsSync(entry)) {
    // Resolve chains before deciding ownership; a matching skill name is not ownership.
    let destination = target;
    const seen = new Set([entry]);
    while (lexists(destination) && lstatSync(destination).isSymbolicLink()) {
      if (seen.has(destination)) return { kind: "other" };
      seen.add(destination);
      destination = path.resolve(path.dirname(destination), readlinkSync(destination));
    }
    const home = path.dirname(path.dirname(staleRoot));
    // linkMissing owns this exact mirror even after the agents entry is removed.
    const missingMirror = path.dirname(entry) === path.join(home, GEMINI_SKILLS_ROOT)
      && readlinkSync(entry) === path.join("..", "..", "..", ".agents", "skills", path.basename(entry))
      && destination === target && !lexists(destination);
    const owned = missingMirror || destination.startsWith(`${staleRoot}${path.sep}`)
      || destination.startsWith(`${sourceReal}${path.sep}`)
      || destination.includes(`${path.sep}skills${path.sep}golem-powers${path.sep}`);
    if (!owned) return { kind: "other" };

    // r7 on #232: a dangling link whose NAME exists in the clone is repaired,
    // never deleted (the MBP's collab-monitor pointed into a deleted worktree).
    const byName = path.join(sourceReal, path.basename(entry));
    return existsSync(byName) ? { kind: "repoint", replacement: byName } : { kind: "dangling" };
  }
  if (realpathSync(entry).startsWith(`${sourceReal}${path.sep}`)) return { kind: "ok" };
  const replacement = path.join(sourceReal, path.basename(target));
  if (target.startsWith(`${staleRoot}${path.sep}`) && existsSync(replacement)) {
    return { kind: "repoint", replacement };
  }
  return { kind: "other" };
}

function lexists(entry) {
  try {
    lstatSync(entry);
    return true;
  } catch {
    return false;
  }
}

export function linkOwnerCatalog({ home, source, apply = false, pin, checkout }) {
  if (!apply && pin && checkout !== pin) {
    console.warn(`catalog skills: checkout HEAD=${checkout ?? "unavailable"} hooks-live pin=${pin}; WARNING new skills link from the checkout`);
  }
  return linkMissing({ home, sourceReal: realpathSync(path.join(source, "skills/golem-powers")), apply,
    catalog: JSON.parse(readFileSync(path.join(source, "skills/catalog.json"), "utf8")) });
}

export function linkMissing({ home, sourceReal, apply, catalog }) {
  // Owner-checkout mode is catalog-scoped. Preflight the whole set before any
  // writes; symlinkSync itself is exclusive if an entry appears after preflight.
  if (catalog) {
    if (catalog.schema !== 1 || !catalog.roots ||
        Object.keys(catalog.roots).sort().join() !== "agents,claude") throw Error("invalid skills catalog");
    const pending = [];
    for (const [root, client] of [[".claude/skills", "claude"], [".agents/skills", "agents"], [".codex/skills", "agents"]]) {
      const names = catalog.roots[client];
      if (!Array.isArray(names) || !names.length || new Set(names).size !== names.length) throw Error(`invalid ${client} catalog`);
      const directory = path.join(home, root);
      if (lexists(directory) && (!lstatSync(directory).isDirectory()) &&
          !(root === ".codex/skills" && existsSync(directory) &&
            realpathSync(directory) === realpathSync(path.join(home, ".agents/skills")))) {
        throw Error(`${root}: existing root is not an owned directory`);
      }
      for (const name of names) {
        if (typeof name !== "string" || !/^[a-z0-9][a-z0-9-]*$/.test(name) || name === "synced") throw Error(`invalid catalog skill: ${name}`);
        const target = path.join(sourceReal, name), entry = path.join(directory, name);
        if (!existsSync(path.join(target, "SKILL.md"))) throw Error(`${name}: catalog source SKILL.md missing`);
        if (lexists(entry)) {
          if (!lstatSync(entry).isSymbolicLink() || !existsSync(entry) || realpathSync(entry) !== realpathSync(target)) {
            throw Error(`${root}/${name}: existing entry conflicts with owner checkout`);
          }
        } else {
          if (root === ".codex/skills" && existsSync(directory) && existsSync(path.join(home, ".agents/skills")) &&
              realpathSync(directory) === realpathSync(path.join(home, ".agents/skills"))) continue;
          pending.push({ entry, target: root === ".codex/skills" ? path.join(home, ".agents/skills", name) : target });
        }
      }
    }
    let linked = 0;
    for (const { entry, target } of pending) {
      // A shared .codex -> .agents root observes the link just created above.
      if (existsSync(entry) && lstatSync(entry).isSymbolicLink() && realpathSync(entry) === realpathSync(target)) continue;
      linked++;
      if (apply) { mkdirSync(path.dirname(entry), { recursive: true }); symlinkSync(target, entry); }
    }
    return { linked };
  }
  const staleRoot = path.join(home, ".golems", "skills");
  const geminiHome = path.join(home, path.dirname(GEMINI_SKILLS_ROOT));
  if (!existsSync(geminiHome)) return { missing: true };
  const agents = path.join(home, ".agents", "skills");
  const gemini = path.join(home, GEMINI_SKILLS_ROOT);
  let linked = 0;
  for (const name of readdirSync(sourceReal).sort()) {
    if (name.startsWith(".") || !existsSync(path.join(sourceReal, name, "SKILL.md"))) continue;
    const agentsEntry = path.join(agents, name);
    // Only mirror golems links: ok (resolves into --source) or repoint (the walk's --apply
    // already fixed it, so dry-run and --apply report the same linked=N).
    if (!lexists(agentsEntry)) continue;
    if (!["ok", "repoint"].includes(classify(agentsEntry, sourceReal, staleRoot).kind)) continue;
    const entry = path.join(gemini, name);
    if (lexists(entry)) continue;
    linked += 1;
    if (!apply) continue;
    mkdirSync(gemini, { recursive: true });
    symlinkSync(path.join("..", "..", "..", ".agents", "skills", name), entry);
  }
  return { linked };
}

export function repointSkills({ home = homedir(), source, apply = false }) {
  if (!source || path.basename(source) !== "golem-powers" || !existsSync(source)) {
    throw new Error(`--source ${source} is not a golem-powers skills directory`);
  }
  const sourceReal = realpathSync(source);
  const staleRoot = path.join(home, ".golems", "skills");
  const report = [];
  for (const root of SKILL_ROOTS) {
    const dir = path.join(home, root);
    if (!existsSync(dir)) {
      report.push({ root, missing: true });
      continue;
    }
    const counts = { ok: 0, repoint: 0, dangling: 0, other: 0 };
    for (const name of readdirSync(dir)) {
      if (name.startsWith(".")) continue;
      const entry = path.join(dir, name);
      const verdict = classify(entry, sourceReal, staleRoot);
      counts[verdict.kind] += 1;
      if (!apply) continue;
      if (verdict.kind === "dangling") unlinkSync(entry);
      if (verdict.kind === "repoint") {
        unlinkSync(entry);
        symlinkSync(verdict.replacement, entry);
      }
    }
    report.push({ root, ...counts });
  }
  return report;
}

if (import.meta.main) {
  try {
    const options = parseArgs(process.argv.slice(2));
    const home = homedir();
    if (options.vendorSkills) {
      for (const line of installVendorSkills({ ...options, home })) console.log(line);
      process.exit(0);
    }
    for (const row of repointSkills({ ...options, home })) {
      if (row.missing) {
        console.log(`~/${row.root}: skipped (missing)`);
        continue;
      }
      console.log(`~/${row.root}: ok=${row.ok} repoint=${row.repoint} dangling=${row.dangling} other=${row.other}`);
    }
    if (options.linkMissing) {
      const result = linkMissing({ home, sourceReal: realpathSync(options.source), apply: options.apply });
      if (result.missing) console.log(`~/${path.dirname(GEMINI_SKILLS_ROOT)}: link-missing skipped (missing)`);
      else console.log(`~/${GEMINI_SKILLS_ROOT}: linked=${result.linked}`);
    }
    console.log(options.apply ? "applied" : "dry-run: nothing changed (pass --apply)");
  } catch (error) {
    console.error(`repoint-skills: ${error.message}`);
    process.exit(1);
  }
}
