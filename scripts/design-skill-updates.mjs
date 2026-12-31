import { spawnSync } from "node:child_process";
import { realpathSync, appendFileSync, copyFileSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, statSync, truncateSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const repository = "EtanHey/golems";
const sources = ["https://github.com/anthropics/claude-plugins-official.git", "https://github.com/emilkowalski/skills.git"];
function command(bin, args, cwd) {
  const env = { ...process.env, PATH: "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin", GH_PROMPT_DISABLED: "1", GIT_TERMINAL_PROMPT: "0", GH_NO_UPDATE_NOTIFIER: "1" };
  const r = spawnSync(bin, args, { cwd, env, encoding: "utf8", timeout: 300000, maxBuffer: 8 * 1024 * 1024 });
  if (r.status !== 0) throw Error(`${bin} ${args[0]} failed (${r.status ?? r.error?.code}): ${r.stderr?.trim().slice(-2000) || "no stderr"}`);
  return r.stdout.trim();
}
export function readHost() {
  if (process.platform !== "darwin") return { platform: process.platform };
  const h = JSON.parse(command("/usr/sbin/system_profiler", ["SPHardwareDataType", "-json"])).SPHardwareDataType[0];
  return { platform: process.platform, machine: h.machine_name, chip: h.chip_type };
}
export async function update({ state, logFile, run = command, host = readHost, refresh, tools = { gh: process.env.GOLEMS_GH ?? "/opt/homebrew/bin/gh", git: process.env.GOLEMS_GIT ?? "/usr/bin/git" } } = {}) {
  mkdirSync(state, { recursive: true, mode: 0o700 });
  mkdirSync(path.dirname(logFile), { recursive: true });
  const log = (message) => { const line = `${new Date().toISOString()} ${message}\n`; appendFileSync(logFile, line, { mode: 0o600 }); process.stdout.write(line); };
  let work;
  try {
    const h = host();
    if (h.platform !== "darwin" || h.machine !== "MacBook Pro" || /\bM1\b/.test(h.chip ?? "")) throw Error("MBP only; M1 and other hosts are refused");
    const { gh, git } = tools;
    if (![gh, git].every((bin) => typeof bin === "string" && path.isAbsolute(bin))) throw Error("gh and git must be pinned absolute paths");
    for (const file of [logFile, path.join(state, "launchd.stdout.log"), path.join(state, "launchd.stderr.log")]) {
      // Preserve launchd's open descriptors; retain only one previous log.
      if (existsSync(file) && statSync(file).size >= 1024 * 1024) { copyFileSync(file, file + ".1"); truncateSync(file, 0); }
    }
    log("START design skill update (existing gh login)");
    run(gh, ["auth", "status", "--hostname", "github.com"]);
    const projectUrl = `https://github.com/${repository}.git`;
    const cache = path.join(state, "unchanged-heads");
    // Only a completed payload comparison can establish a reusable no-op.
    if (existsSync(cache)) {
      const previous = readFileSync(cache, "utf8").split("\n");
      if (previous.length === 3 && previous.every(sha => /^[a-f0-9]{40}$/.test(sha)) &&
          [projectUrl, ...sources].every((url, i) => {
            const ref = i === 0 ? "refs/heads/master" : "HEAD";
            return run(git, ["ls-remote", url, ref]) === `${previous[i]}\t${ref}`;
          })) {
        log("NOOP project and upstream heads unchanged");
        return { status: "NOOP", base: previous[0] };
      }
    }
    work = mkdtempSync(path.join(state, "work-"));
    const project = path.join(work, "golems"), clones = [path.join(work, "anthropic"), path.join(work, "emil")];
    run(git, ["clone", "--depth", "1", "--branch", "master", projectUrl, project]);
    const base = run(git, ["rev-parse", "HEAD"], project);
    for (const [i, url] of sources.entries()) {
      run(git, ["clone", "--depth", "1", url, clones[i]]);
      if (!lstatSync(path.join(clones[i], i === 0 ? "plugins/frontend-design/skills" : "skills")).isDirectory()) throw Error(`upstream skills root is not a regular directory: ${i}`);
    }
    const expected = clones.map((cwd) => run(git, ["rev-parse", "HEAD"], cwd));
    log(`BASE ${base} UPSTREAM ${expected.join(" ")}`);
    const copier = refresh ?? (await import(pathToFileURL(path.join(project, "skills/golem-powers/golem-install/scripts/refresh-vendor.mjs")))).refreshVendor;
    const result = await copier({ vendor: path.join(project, "skills/vendor"), clones, expected, apply: true });
    if (!result.changed) {
      const snapshot = path.join(work, "heads");
      writeFileSync(snapshot, [base, ...expected].join("\n"));
      renameSync(snapshot, cache);
      log("NOOP payload hashes unchanged"); return { status: "NOOP", base };
    }
    const branch = "auto/design-skills";
    const proposals = (state) => JSON.parse(run(gh, ["pr", "list", "--repo", repository, "--head", branch, "--state", state, "--limit", "1000", "--json", "url,body,mergedAt,isCrossRepository,headRepositoryOwner"], project))
      .filter((pr) => pr.isCrossRepository === false && pr.headRepositoryOwner?.login === "EtanHey");
    const existing = proposals("open");
    const pinLine = `Upstream pins: ${expected.join(" ")}`;
    if (!existing.length && proposals("closed").some((pr) => pr.mergedAt === null && pr.body?.split("\n").includes(pinLine))) {
      log("NOOP rejected pair, not reopening"); return { status: "NOOP", base };
    }
    const ref = `refs/heads/${branch}`;
    const remote = run(git, ["ls-remote", "origin", ref], project).split("\n").map((line) => line.split(/\s+/)).find(([, name]) => name === ref)?.[0] ?? "";
    if (remote) run(git, ["fetch", "--depth", "2", "origin", ref], project);
    run(git, ["switch", "-c", branch], project);
    run(git, ["add", "--", "skills/vendor"], project);
    // Compare data, not commit IDs: every run starts from the latest master.
    const same = remote && !run(git, ["diff", "--cached", "--name-only", "FETCH_HEAD", "--", "skills/vendor"], project);
    if (same && existing.length) { log(`NOOP proposal pins unchanged: ${existing[0].url}`); return { status: "NOOP", base }; }
    if (!same) {
      if (remote) {
        try {
          const [author, committer, parents] = run(git, ["show", "--no-patch", "--format=%ae%n%ce%n%P", remote], project).split("\n");
          const bots = ["design-skills@users.noreply.github.com", "41898282+github-actions[bot]@users.noreply.github.com"];
          if (![author, committer].some((email) => bots.includes(email)) || !/^[a-f0-9]{40}$/.test(parents ?? "")) throw Error("tip is not a single-parent bot commit");
          run(git, ["fetch", "--unshallow", "origin", "+refs/heads/master:refs/remotes/origin/master"], project);
          run(git, ["merge-base", "--is-ancestor", parents, "origin/master"], project);
        } catch (error) { throw Error(`REFUSED replacing bot branch ${remote}: ${error.message}`); }
      }
      run(git, ["-c", "user.name=designSkillsUpdater", "-c", "user.email=design-skills@users.noreply.github.com", "commit", "-m", "chore(skills): propose design upstream refresh"], project);
      const helper = `!'${gh.replace(/'/g, "'\\''")}' auth git-credential`;
      // Only the fixed bot branch may be replaced; concurrent changes fail the lease.
      run(git, ["-c", "credential.helper=", "-c", `credential.helper=${helper}`, "push", `--force-with-lease=refs/heads/${branch}:${remote}`, "origin", `HEAD:refs/heads/${branch}`], project);
    }
    const body = path.join(work, "PR.md");
    writeFileSync(body, `Upstream pins: ${expected.join(" ")}\n\n` + "Refreshes changed design skill payloads and pins from the official upstreams. Copied as inert data; no upstream code ran or was installed. The bot-owned auto/design-skills branch is replaced on each refresh; do not push manual changes there. Read every changed instruction before merge and apply normal independent review/CI. No automatic merge or approval.\n\nLoop-record: implementer=automation/upstream-sync/default reviewer=none rounds=0/0 defects=0 role=worker\n\n— designSkillsUpdater (MacBook automation, existing gh login)\n");
    const title = `chore(skills): refresh design upstreams ${expected.map((sha) => sha.slice(0, 12)).join(" / ")}`;
    const url = existing[0]?.url ?? run(gh, ["pr", "create", "--repo", repository, "--base", "master", "--head", branch, "--title", title, "--body-file", body], project);
    if (existing.length) run(gh, ["pr", "edit", url, "--repo", repository, "--title", title, "--body-file", body], project);
    const number = new URL(url).pathname.match(/\/pull\/(\d+)$/)?.[1];
    if (!number) throw Error(`unexpected PR URL: ${url}`);
    run("/bin/bash", ["scripts/ci/pr-size-labels.sh", "compute", number, "--repo", repository], project);
    const status = existing.length ? "PR_UPDATED" : "PR_OPENED";
    log(`${status} ${url}`); return { status, url, base };
  } catch (error) { log(`ERROR ${error.message}`); throw error; }
  finally { if (work) rmSync(work, { recursive: true, force: true }); }
}
function isMain() {
  if (!process.argv[1]) return false;
  try { return realpathSync(process.argv[1]) === fileURLToPath(import.meta.url); }
  catch { return false; }
}

if (isMain()) {
  const root = path.join(homedir(), ".golems/state/design-skill-updates");
  update({ state: root, logFile: path.join(root, "updates.log") }).catch((error) => { console.error(`ERROR design skill updater: ${error.message}`); process.exitCode = 1; });
}
