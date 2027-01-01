import { afterEach, describe, expect, test } from "bun:test";
import { execFileSync, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, copyFileSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const here = resolve(import.meta.dir, "../ratchet");
const scratch = [];

afterEach(() => {
  for (const path of scratch.splice(0)) rmSync(path, { recursive: true, force: true });
});

test("ratchet commands run through symbolic links", () => {
  const cwd = mkdtempSync(join(tmpdir(), "ratchet-links-"));
  scratch.push(cwd);
  for (const [name, code, diagnostic] of [
    ["table", 2, "--rows is required"],
    ["check-comment", 2, "--repo is required"],
    ["live-freshness", 1, "incomplete PR scope"],
    ["m1-perf", 2, "--rows, --head and --out are required"],
    ["schedule", 2, "table exit code required"],
    ["run-rows", 2, "--rows, --head and --out are required"],
    ["join-results", 1, "ENOENT: no such file or directory, open 'scripts/ratchet/rows.json'"],
    ["prune-runs", 2, "usage: prune-runs.mjs"],
  ]) {
    const link = join(cwd, name + ".mjs");
    symlinkSync(join(here, name + ".mjs"), link);
    const args = name === "prune-runs" ? ["--invalid"] : [];
    const result = spawnSync("node", [link, ...args], {
      cwd, encoding: "utf8", env: { PATH: process.env.PATH, RATCHET_PR_BASE: "base" },
    });
    expect([name, result.status]).toEqual([name, code]);
    expect(result.stderr).toContain(diagnostic);
    // local-run.sh imports table.mjs from an inline script whose first argument is a commit, not a file.
    const imported = spawnSync("node", ["--input-type=module", "-e", `await import("${join(here, name + ".mjs")}")`, "a".repeat(40)], { cwd, encoding: "utf8", env: { PATH: process.env.PATH } });
    expect([name, imported.status, imported.stderr]).toEqual([name, 0, ""]);
  }
}, 30000);

function repo() {
  const path = mkdtempSync(join(tmpdir(), "ratchet-mac-"));
  scratch.push(path);
  const git = (...args) => execFileSync("git", ["-C", path, ...args], { encoding: "utf8", stdio: "pipe" });
  git("init", "-q");
  const commit = (message) => {
    git("add", "-A");
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message);
    return git("rev-parse", "HEAD").trim();
  };
  return { path, git, commit };
}

describe("guarded-paths.sh (B1: FAIL, never skip, on a git error or a large diff)", () => {
  const guarded = (cwd, base, head) => spawnSync("bash", [join(here, "guarded-paths.sh"), base, head], { cwd, encoding: "utf8" });

  test("a guarded path is found even past a >64 KiB path list, and an unguarded diff is not", () => {
    const { path, commit } = repo();
    writeFileSync(join(path, "README"), "x\n");
    const base = commit("base");
    mkdirSync(join(path, "zdocs"));
    for (let i = 0; i < 4000; i += 1) writeFileSync(join(path, "zdocs", `page-${String(i).padStart(5, "0")}-with-a-long-name.md`), "x\n");
    const unguarded = commit("docs");
    expect(guarded(path, base, unguarded).status).toBe(1);
    mkdirSync(join(path, "scripts/hooks"), { recursive: true });
    writeFileSync(join(path, "scripts/hooks/a.py"), "x\n");
    const head = commit("hook");
    // The guarded path sorts FIRST, so an early-exiting grep would SIGPIPE the rest of the list.
    expect(execFileSync("git", ["-C", path, "diff", "--name-only", `${base}...${head}`], { encoding: "utf8" }).startsWith("scripts/hooks/a.py")).toBe(true);
    const names = execFileSync("git", ["-C", path, "diff", "--name-only", `${base}...${head}`], { encoding: "utf8" });
    expect(names.length).toBeGreaterThan(64 * 1024);
    expect(guarded(path, base, head).status).toBe(0);
  });

  test("a git error (unknown base) exits 2, never 'not guarded'", () => {
    const { path, commit } = repo();
    writeFileSync(join(path, "README"), "x\n");
    const head = commit("only");
    const out = guarded(path, "f".repeat(40), head);
    expect(out.status).toBe(2);
  });
});

describe("post decision (B2 + M3)", () => {
  const H = "c".repeat(40);
  const decide = (...args) => spawnSync("bash", ["-c", `source "${join(here, "lib.sh")}"; ratchet_post_mode "$@"`, "decide", ...args], { encoding: "utf8" }).stdout.trim();
  // args: install head with_count private_manifest private_files_count here_head here_dirty

  test("only the PR head, unmodified suite, run from a clean checkout AT the head, posts", () => {
    expect(decide(H, H, "0", "", "0", H, "0")).toBe("post");
  });

  test("any override that changes what is measured is a replay and never posts", () => {
    expect(decide("a".repeat(40), H, "0", "", "0", H, "0")).toMatch(/^replay/);
    expect(decide(H, H, "1", "", "0", H, "0")).toMatch(/^replay/);
    expect(decide(H, H, "0", "/x/manifest.json", "0", H, "0")).toMatch(/^replay/);
    expect(decide(H, H, "0", "", "1", H, "0")).toMatch(/^replay/);
  });

  test("a head run from another commit's scripts, or a dirty checkout, is refused", () => {
    expect(decide(H, H, "0", "", "0", "d".repeat(40), "0")).toMatch(/^refuse/);
    expect(decide(H, H, "0", "", "0", H, "1")).toMatch(/^refuse/);
  });
});

describe("local-run.sh main checkout resolution", () => {
  test("root and linked worktree invocations resolve MAIN to the main checkout", () => {
    const { path, git, commit } = repo();
    git("config", "core.hooksPath", "/dev/null");
    git("config", "commit.gpgsign", "false");
    const script = "scripts/ratchet/local-run.sh";
    mkdirSync(join(path, "scripts/ratchet"), { recursive: true });
    copyFileSync(join(here, "local-run.sh"), join(path, script));
    const stop = join(path, "stop-after-main.sh");
    // Stop the real entry point before Node, network, installs or receipt writes.
    writeFileSync(stop, `trap 'if [[ "$BASH_COMMAND" == REPO_SLUG=* ]]; then printf "%s\\n" "$MAIN"; exit 0; fi' DEBUG\n`);
    commit("fixture");
    const linked = join(path, "linked worktree");
    git("-c", "core.hooksPath=/dev/null", "worktree", "add", "-q", "--detach", linked);
    const expected = execFileSync("pwd", ["-P"], { cwd: path, encoding: "utf8" }).trim();
    for (const cwd of [path, linked]) {
      const out = spawnSync("bash", [join(cwd, script), "--pr", "763"], {
        cwd, encoding: "utf8", env: { ...process.env, BASH_ENV: stop },
      });
      expect({ cwd, status: out.status, stderr: out.stderr, main: out.stdout.trim() }).toEqual({
        cwd, status: 0, stderr: "", main: expected,
      });
    }
  });
});

test("scratch install fetches the selected master and restores GitHub even on failure", () => {
  const script = readFileSync(join(here, "local-run.sh"), "utf8");
  const step = script.split('|| held=""\n')[1].split('echo "local-run: install exit')[0];
  const { path, git, commit } = repo();
  writeFileSync(join(path, "README"), "base");
  const base = commit("base");
  git("branch", "-M", "master");
  const clone = join(path, "clone");
  git("clone", "-q", path, clone);
  git("-C", clone, "checkout", "-q", "--detach");
  writeFileSync(join(clone, "pin"), "fixture");
  git("-C", clone, "add", "pin");
  git("-C", clone, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "fixture pin");
  const pin = git("-C", clone, "rev-parse", "HEAD").trim();
  const probe = join(path, "probe");
  writeFileSync(probe, `#!/bin/bash
set -eu
git config --file .git/config --get remote.origin.url > "$RUN/raw-origin"
git fetch -q origin +refs/heads/master:refs/remotes/origin/master
git rev-parse origin/master
exit "$RESULT"
`, { mode: 0o755 });
  for (const [sha, result] of [[pin, 1], [base, 0]]) {
    const run = join(path, sha);
    mkdirSync(run);
    git("-C", clone, "checkout", "-q", "--detach", sha);
    git("-C", clone, "remote", "set-url", "origin", "https://github.com/fixture/repo.git");
    const out = spawnSync("bash", ["-euc", step], { encoding: "utf8", env: {
      PATH: process.env.PATH, GIT_ALLOW_PROTOCOL: "file", REPO_SLUG: "fixture/repo",
      CLONE: clone, SCRATCH: run, SH: run, RUN: run, NODE: probe, INSTALLED: sha, held: "", RESULT: String(result),
    } });
    expect([out.status, out.stderr]).toEqual([0, ""]);
    expect(readFileSync(join(run, "install.log"), "utf8").trim()).toBe(sha);
    expect(readFileSync(join(run, "install.rc"), "utf8").trim()).toBe(String(result));
    expect(readFileSync(join(run, "raw-origin"), "utf8").trim()).toBe("https://github.com/fixture/repo.git");
    expect(git("-C", clone, "config", "--file", ".git/config", "--name-only", "--list")).not.toMatch(/^url\./m);
    expect(git("-C", clone, "remote", "get-url", "origin").trim()).toBe("https://github.com/fixture/repo.git");
  }
});

describe("local-run.sh PR body forwarding", () => {
  const H = "c".repeat(40);
  function fixture(realTable = false) {
    const path = mkdtempSync(join(tmpdir(), "ratchet-local-run-"));
    scratch.push(path);
    const bin = join(path, "bin");
    mkdirSync(bin);
    mkdirSync(join(path, "repo/.git"), { recursive: true });
    const stub = (name, body) => writeFileSync(join(bin, name), `#!/usr/bin/env bash\nset -euo pipefail\n${body}\n`, { mode: 0o755 });
    // Exercise the real shell entry point; isolate installs, keys, rows and network calls.
    stub("git", `
      if [ -n "\${FIXTURE_BASE:-}" ] && [ "$1" = -C ] && [[ "$2" = */scripts/ratchet ]]; then
        exec "$REAL_GIT" "$@"
      fi
      if [ "$1" = -C ]; then shift 2; fi
      case "$1" in
        ls-remote)
          touch "$FIXTURE/remote-read"
          [ -z "\${FIXTURE_PENDING:-}" ] || exit 1
          [ "\${!#}" = refs/heads/fixture-branch ] || exit 1
          [ -z "\${REMOTE_FAIL:-}" ] || exit 2
          printf '%s\\trefs/heads/fixture-branch\\n' "\${REMOTE_HEAD:-$FIXTURE_HEAD}" ;;
        merge-base) echo "$2" ;;
        rev-parse)
          if [ "\${!#}" = refs/heads/fixture-branch ] && [ -n "\${NO_LOCAL:-}" ]; then exit 1; fi
          if [ "\${!#}" = HEAD ] && [ -f "$FIXTURE/lease-head" ] && [ -n "\${MOVE_LOCAL:-}" ]; then echo "$FIXTURE_HEAD"; exit; fi
          if [ "\${!#}" = --git-common-dir ]; then echo "$FIXTURE/repo/.git"; else echo "\${FIXTURE_PENDING:-$FIXTURE_HEAD}"; fi ;;
        worktree) printf '%s\\n' "$*" >> "$FIXTURE/git-worktree" ;;
        status)
          if [ -f "$FIXTURE/lease-head" ]; then mode="\${LATE_STATUS:-}"; else mode="\${EARLY_STATUS:-}"; fi
          case "$mode" in dirty) echo ' M tracked' ;; error) exit 1 ;; esac ;;
        remote|fetch|checkout|init) ;;
        config) [[ "$2" = url.*/install.git.insteadOf || "$2" = --unset && "$3" = url.*/install.git.insteadOf ]] || exit 1 ;;
        push) [[ "$3" = */install.git ]] && [ "$4" = "\${FIXTURE_PENDING:-$FIXTURE_HEAD}:refs/heads/master" ] || exit 1 ;;
        clone) while [ "$#" -gt 1 ]; do shift; done; mkdir -p "$1" ;;
        *) echo "unexpected git: $*" >&2; exit 1 ;;
      esac`);
    stub("gh", `
      printf '%s ' "$@" >> "$FIXTURE/gh-calls"
      printf '\\n' >> "$FIXTURE/gh-calls"
      case "$1 $2" in
        'pr view')
          case "$*" in
            *baseRefOid*)
              if [ -n "\${STALE_HEAD:-}" ] && [ ! -f "$FIXTURE/sleeps" ]; then FIXTURE_HEAD="$STALE_HEAD"; fi
              echo "$FIXTURE_HEAD fixture-branch \${PR_STATE:-OPEN} \${FIXTURE_BASE:-$FIXTURE_HEAD}" ;;
            *) echo "\${FIXTURE_MOVED:-$FIXTURE_HEAD} fixture-branch OPEN" ;;
          esac ;;
        'api repos/EtanHey/golems/pulls/763')
          if [ "$BODY_FETCH_FAIL" = 1 ]; then echo 'body fetch failed' >&2; exit 1; fi
          cat "$FIXTURE/fetched-body.md" ;;
        'api user') echo EtanHey ;;
        'api repos/'*'/actions/workflows/ratchet.yml/runs?'*) echo '{"workflow_runs":[]}' ;;
        *) echo "unexpected gh: $*" >&2; exit 1 ;;
      esac`);
    stub("ssh-keygen", `
      while [ "$1" != -f ]; do shift; done
      : > "$2"
      echo 'ssh-ed25519 fixture' > "$2.pub"`);
    stub("sleep", 'echo "$*" >> "$FIXTURE/sleeps"');
    stub("chflags", ":");
    stub("python3", ":");
    stub("node", `
      case "$1" in
        -e|--input-type=module) exec "$REAL_NODE" "$@" ;;
        --version) echo 'v22.0.0-fixture' ;;
        */install-hooks.mjs)
          sh -c 'command -v node' > "$FIXTURE/install-node"
          printf '%s\\n' "\${GOLEMS_HEAVY_SUITE_HELD-unset}" > "$FIXTURE/install-held"
          printf '%s\\n' "\${GOLEMS_HEAVY_HOME-unset}" > "$FIXTURE/install-heavy-home"
          echo "\${FIXTURE_INSTALL:-fixture installer}"; exit "\${FIXTURE_INSTALL_RC:-0}" ;;
        */run-rows.mjs)
          printf '%s\\n' "$RATCHET_PR_HEAD" > "$FIXTURE/lease-head"
          sh -c 'command -v node' > "$FIXTURE/rows-node"
          printf '%s' "$PATH" > "$FIXTURE/rows-path"
          while [ "$1" != --out ]; do shift; done
          printf '{"head_sha":"%s","results":{"keep":0,"limit":0,"shared":0}}' "$FIXTURE_HEAD" > "$2" ;;
        */table.mjs)
          if [ -n "\${FIXTURE_BASE:-}" ]; then exec "$REAL_NODE" "$@"; fi
          printf '%s\\n' "$@" > "$FIXTURE/table-args" ;;
        */prune-runs.mjs) printf '%s\\n' "$*" >> "$FIXTURE/prune-calls" ;;
        *) echo "unexpected node: $*" >&2; exit 1 ;;
      esac`);
    const body = "ratchet-loosen: installed-skill-parity lead ruling: candidate parity metric\n";
    writeFileSync(join(path, "fetched-body.md"), body);
    const dir = realTable ? join(path, "repo/scripts/ratchet") : here;
    const child = { PATH: process.env.PATH };
    const invoke = (args = [], env = {}) => spawnSync("bash", [join(dir, "local-run.sh"), "--pr", "763", ...args], {
      encoding: "utf8", env: { PATH: `${bin}:${process.env.PATH}`, HOME: join(path, "home"),
        GH_TOKEN: "fixture-token", FIXTURE: path, FIXTURE_HEAD: H, BODY_FETCH_FAIL: "0",
        REAL_NODE: execFileSync("node", ["-p", "process.execPath"], { encoding: "utf8", env: child }).trim(), ...env },
    });
    const tableArgs = () => readFileSync(join(path, "table-args"), "utf8").trim().split("\n");
    return { path, body, invoke, tableArgs };
  }

  function behind(change, extra = []) {
    const f = fixture(true);
    const cwd = join(f.path, "repo"), dir = join(cwd, "scripts/ratchet");
    mkdirSync(dir, { recursive: true });
    for (const file of ["local-run.sh", "lib.sh", "table.mjs"]) copyFileSync(join(here, file), join(dir, file));
    const env = { PATH: process.env.PATH, HOME: f.path };
    const git = (...args) => execFileSync("git", args, { cwd, env, encoding: "utf8" }).trim();
    git("init", "-q");
    function commit(rows) {
      writeFileSync(join(dir, "rows.json"), JSON.stringify({ schema: 1, rows }));
      git("add", "scripts");
      git("-c", "user.name=test", "-c", "user.email=test@localhost", "commit", "--allow-empty", "-qm", "rows");
      return git("rev-parse", "HEAD");
    }
    const row = (id, ceiling = 0) => ({ id, metric: id, direction: "max", ceiling, runner: "mac",
      kind: "real", bug_sha: "a".repeat(40), fix_sha: "b".repeat(40), command: "measure" });
    const common = commit([row("keep"), row("limit")]);
    const base = commit([row("keep"), row("limit"), row("shared"), ...extra.map(id => row(id))]);
    git("checkout", "-q", "--detach", common);
    const head = commit([row("keep"), row("shared"), ...(change === "remove" ? [] : [row("limit", change === "loosen" ? 1 : 0)])]);
    return f.invoke(["--no-post"], { FIXTURE_HEAD: head, FIXTURE_BASE: base,
      REAL_GIT: execFileSync("sh", ["-c", "command -v git"], { env, encoding: "utf8" }).trim() });
  }

  test("Mac table reports upstream additions once without failing", () => {
    const out = behind("keep", ["first", "second"]);
    expect(out.stdout.split("\n").filter(line => line.includes("behind master")))
      .toEqual(["local-run: behind master, missing new rows: first, second"]);
    expect(out.status).toBe(0);
  });

  test("Mac table refuses only the row removed on the branch", () => {
    const out = behind("remove", ["upstream"]);
    expect(out.status).toBe(1);
    expect(out.stdout.match(/Loosened .*?\(row removed\)/g)).toEqual(["Loosened `limit` (row removed)"]);
    expect(out.stdout).toContain("missing new rows: upstream");
  });

  test("Mac table refuses a looser ceiling without reporting shared additions", () => {
    const out = behind("loosen");
    expect(out.status).toBe(1);
    expect(out.stdout).toContain("Loosened `limit` (ceiling 0 → 1)");
    expect(out.stdout).not.toContain("behind master");
  });

  test("HOME-sensitive shim cannot split install and row Node resolution or truncate PATH", () => {
    const f = fixture();
    const shim = join(f.path, "shim"), native = join(f.path, "native node");
    mkdirSync(shim); mkdirSync(native);
    copyFileSync(join(f.path, "bin/node"), join(native, "node"));
    // Model Vite+: launching under real HOME prepends its native runtime; scratch
    // HOME leaves the shim first. The initial resolution must happen before HOME changes.
    writeFileSync(join(shim, "node"), `#!/usr/bin/env bash
if [ "$HOME" = "$FIXTURE/home" ]; then export PATH="$FIXTURE/native node:$PATH"; fi
exec "$FIXTURE/native node/node" "$@"
`, { mode: 0o755 });
    const callerPath = `${shim}:${join(f.path, "bin")}:${process.env.PATH}`;
    const out = f.invoke(["--no-post"], { PATH: callerPath });
    expect(out.status).toBe(0);
    const selected = join(native, "node");
    expect(readFileSync(join(f.path, "install-node"), "utf8").trim()).toBe(selected);
    expect(readFileSync(join(f.path, "rows-node"), "utf8").trim()).toBe(selected);
    expect(readFileSync(join(f.path, "rows-path"), "utf8")).toBe(`${native}:${callerPath}`);
    const log = out.stdout.match(/local-run: run dir (.+)/)[1];
    expect(readFileSync(join(log, "node.log"), "utf8")).toContain(selected);
    expect(readFileSync(join(log, "node.log"), "utf8")).toContain("v22.0.0-fixture");
  });

  test("post mode fetches the exact PR body and forwards its run file, overriding a supplied body", () => {
    const f = fixture();
    const supplied = join(f.path, "supplied body.md");
    writeFileSync(supplied, "ratchet-loosen: other caller-supplied ruling\n");
    const out = f.invoke(["--pr-body-file", supplied]);
    expect(out.status).toBe(0);
    const args = f.tableArgs();
    expect(args).toContain("--pr-body-file");
    const bodyPath = args[args.indexOf("--pr-body-file") + 1];
    expect(bodyPath.startsWith(join(f.path, "repo/docs.local/ratchet-runs", `pr763-${H.slice(0, 12)}-`))).toBe(true);
    expect(bodyPath.endsWith("/pr-body.md")).toBe(true);
    expect(readFileSync(bodyPath, "utf8")).toBe(f.body);
    expect(args).toContain("--pr");
    expect(readFileSync(join(f.path, "gh-calls"), "utf8")).toContain("api repos/EtanHey/golems/pulls/763 --jq .body");
  });

  test("a failed body fetch refuses to post or invoke table.mjs", () => {
    const f = fixture();
    const out = f.invoke([], { BODY_FETCH_FAIL: "1" });
    expect(out.status).toBe(2);
    expect(out.stderr).toContain("refusing to post");
    expect(existsSync(join(f.path, "table-args"))).toBe(false);
    expect(readFileSync(join(f.path, "gh-calls"), "utf8")).not.toMatch(/run list|ratchet\.yml\/runs/);
  });

  for (const args of [["--no-post"], ["--install", "a".repeat(40)]]) {
    test(`${args[0]} forwards an optional body file without fetching or posting`, () => {
      const f = fixture();
      const body = join(f.path, "replay body.md");
      writeFileSync(body, f.body);
      const out = f.invoke([...args, "--pr-body-file", body]);
      expect(out.status).toBe(0);
      const forwarded = f.tableArgs();
      expect(forwarded[forwarded.indexOf("--pr-body-file") + 1]).toBe(body);
      expect(forwarded).not.toContain("--pr");
      expect(readFileSync(join(f.path, "gh-calls"), "utf8")).not.toContain("api repos/");
    });
  }

  test("an expired wait for a suite slot stops the table before a row, and is no failed row", () => {
    for (const [said, code] of [
      ["private regression gate: WAIT EXPIRED: slot wait timed out (slot=0: pid=7)", "75"],
      ["install-hooks: NOT RUN", "75"],
      // The words and the code of a gate from before the line.
      ["private regression gate: REFUSED: slot wait timed out; refusing START (behind ticket 7)", "1"],
      ["private regression gate: REFUSED: load gate timed out (load=50 limit=28); refusing execution", "1"],
    ]) {
      const f = fixture();
      const out = f.invoke(["--no-post"], { FIXTURE_INSTALL: said, FIXTURE_INSTALL_RC: code });
      expect({ status: out.status, stderr: out.stderr }).toEqual({ status: 75, stderr: expect.stringContaining("WAIT EXPIRED: NOT MEASURED, no row ran") });
      if (said.startsWith("private")) expect(out.stderr).toContain(said);
      expect(existsSync(join(f.path, "rows-path"))).toBe(false);
    }
    // A suite that failed is no wait: the rows still run and show the refused install.
    const f = fixture();
    const failed = f.invoke(["--no-post"], { FIXTURE_INSTALL: "private regression gate: REFUSED: private regression suite failed", FIXTURE_INSTALL_RC: "1" });
    expect(failed.stderr).not.toContain("NOT MEASURED"); expect(existsSync(join(f.path, "rows-path"))).toBe(true);
  });

  test("the installer in its scratch HOME is told where the receipt of the outer slot is", () => {
    // An older heavy-run parent does not name the place; a newer one does, and its word stays.
    for (const [given, told] of [[{}, null], [{ GOLEMS_HEAVY_HOME: "/fixture/elsewhere" }, "/fixture/elsewhere"]]) {
      const f = fixture();
      const out = f.invoke(["--no-post"], given);
      expect(out.status, out.stderr).toBe(0);
      expect(readFileSync(join(f.path, "install-heavy-home"), "utf8").trim()).toBe(told ?? join(f.path, "home"));
    }
  });

  test("an old commit whose private gate refuses every held slot is replayed without the marker", () => {
    // The stubbed python3 answers the question "is a slot needed here?" with no; the clone has no gate that knows the line.
    const f = fixture();
    const out = f.invoke(["--no-post"], { GOLEMS_HEAVY_SUITE_HELD: "123" });
    expect(out.status, out.stderr).toBe(0);
    expect(readFileSync(join(f.path, "install-held"), "utf8")).toBe("\n");
  });

  test("--no-post still accepts runs without a PR body file", () => {
    const f = fixture();
    expect(f.invoke(["--no-post"]).status).toBe(0);
    expect(f.tableArgs()).not.toContain("--pr-body-file");
  });

  test("install replay uses the PR only as a lease without reading its remote branch", () => {
    const f = fixture(), install = 'a'.repeat(40);
    const out = f.invoke(['--install', install], { REMOTE_FAIL: '1' });
    expect(out.status).toBe(0);
    expect(existsSync(join(f.path, 'remote-read'))).toBe(false);
    expect(readFileSync(join(f.path, 'lease-head'), 'utf8').trim()).toBe(H);
    expect(f.tableArgs()).not.toContain('--pr');
  });

  test("remote head agreement runs immediately and a stale PR is reread", () => {
    for (const stale of ['', 'a'.repeat(40)]) {
      const f = fixture();
      const out = f.invoke(['--no-post'], { STALE_HEAD: stale });
      expect(out.status).toBe(0);
      const sleeps = join(f.path, 'sleeps');
      expect(existsSync(sleeps)).toBe(Boolean(stale));
      if (stale) expect(readFileSync(sleeps, 'utf8')).toBe('10\n');
      const args = f.tableArgs();
      expect(args[args.indexOf('--head') + 1]).toBe(H);
    }
  });

  test("remote head mismatch stops after six retries and reports both commits", () => {
    const f = fixture(), remote = 'a'.repeat(40);
    const out = f.invoke([], { REMOTE_HEAD: remote });
    expect(out.status).toBe(2);
    expect(out.stderr.trim().split('\n')).toHaveLength(1);
    expect(out.stderr).toContain(H);
    expect(out.stderr).toContain(remote);
    expect(readFileSync(join(f.path, 'sleeps'), 'utf8')).toBe('10\n'.repeat(6));
    expect(readFileSync(join(f.path, 'gh-calls'), 'utf8').match(/pr view/g)).toHaveLength(7);
    expect(out.stdout).not.toContain('run dir');
  });

  test("remote head lookup failure stops before measurement", () => {
    const f = fixture();
    const out = f.invoke([], { REMOTE_FAIL: '1' });
    expect(out.status).toBe(2);
    expect(out.stderr).toContain('cannot read remote branch');
    expect(out.stdout).not.toContain('run dir');
  });

  test("pending push installs/posts the exact candidate and probes the current remote lease", () => {
    const f = fixture(), pending = 'a'.repeat(40);
    const out = f.invoke(['--head', pending], { FIXTURE_PENDING: pending });
    expect({ status: out.status, stderr: out.stderr }).toEqual({ status: 0, stderr: '' });
    const args = f.tableArgs();
    expect(args[args.indexOf('--head') + 1]).toBe(pending);
    expect(args).toContain('--pr');
    expect(readFileSync(join(f.path, 'lease-head'), 'utf8').trim()).toBe(H);
    expect(readFileSync(join(f.path, 'git-worktree'), 'utf8')).toEndWith(` ${H}\n`);
    expect(readFileSync(join(f.path, 'gh-calls'), 'utf8')).not.toMatch(/run list|ratchet\.yml\/runs/);
    // R14 incident: pre-push runs a CANDIDATE's local-run.sh, so it must never prune (retention runs in post-merge-live).
    expect(existsSync(join(f.path, 'prune-calls'))).toBe(false);
  });

  test("pending checkout posts without a local branch named for the PR", () => {
    const f = fixture(), pending = 'a'.repeat(40);
    expect(f.invoke(['--head', pending], { FIXTURE_PENDING: pending, NO_LOCAL: '1' }).status).toBe(0);
    expect(f.tableArgs()).toContain('--pr');
  });

  test("pending checkout must be clean at the candidate even with no posting", () => {
    const pending = 'a'.repeat(40);
    for (const change of [{ FIXTURE_PENDING: H }, { EARLY_STATUS: 'dirty' }, { EARLY_STATUS: 'error' }, { PR_STATE: 'CLOSED' }]) {
      const f = fixture();
      const out = f.invoke(['--head', pending, '--no-post'], { FIXTURE_PENDING: pending, ...change });
      expect(out.status).toBe(2);
      expect(out.stdout).not.toContain('run dir');
    }
  });

  test("pending checkout refuses changes and unreadable status before posting", () => {
    const pending = 'a'.repeat(40);
    for (const change of [{ MOVE_LOCAL: '1' }, { LATE_STATUS: 'dirty' }, { LATE_STATUS: 'error' }]) {
      const f = fixture();
      expect(f.invoke(['--head', pending], { FIXTURE_PENDING: pending, ...change }).status).toBe(2);
      expect(existsSync(join(f.path, 'table-args'))).toBe(false);
    }
  });

  test("pending head rejects a different checkout tip or a PR that moves during measurement", () => {
    const f = fixture(), pending = 'a'.repeat(40);
    expect(f.invoke(['--head', pending]).status).toBe(2);
    const moved = f.invoke(['--head', pending], { FIXTURE_PENDING: pending, FIXTURE_MOVED: 'b'.repeat(40) });
    expect(moved.status).toBe(2); expect(moved.stderr).toContain('PR changed');
    expect(existsSync(join(f.path, 'table-args'))).toBe(false);
  });
});

describe("status.sh (M1: an installer that fails to run is FAIL, never 0 problems)", () => {
  function fakeClone(installer) {
    const { path, commit } = repo();
    mkdirSync(join(path, "scripts/hooks"), { recursive: true });
    writeFileSync(join(path, "scripts/hooks/install-hooks.mjs"), installer);
    return { path, sha: commit("fake installer") };
  }
  const status = ({ path, sha }) => spawnSync("bash", [join(here, "mac/status.sh")], {
    encoding: "utf8", env: { ...process.env, RATCHET_RUN: path, RATCHET_CLONE: path, RATCHET_HOME: path, RATCHET_INSTALLED: sha },
  });

  test("a crashing installer FAILs", () => {
    expect(status(fakeClone("throw new Error('boom');\n")).status).not.toBe(0);
  });

  test("an installer that prints no complete status FAILs", () => {
    expect(status(fakeClone("console.log('hooks-live=x master=x drift=0');\n")).status).not.toBe(0);
  });

  test("a complete status with no problems prints 0", () => {
    const out = status(fakeClone("console.log('hooks-live=x master=x drift=0');\nconsole.log('settings-drift=0');\nprocess.exit(1);\n"));
    expect(out.status).toBe(0);
    expect(out.stdout.trim().split("\n").pop()).toBe("0");
  });
});


describe("live-rows.sh merged PR rulings", () => {
  function fixture(body) {
    mkdirSync(resolve("docs.local/ratchet-tests"), { recursive: true });
    const path = mkdtempSync(resolve("docs.local/ratchet-tests/live-"));
    scratch.push(path);
    const bin = join(path, "bin"), scripts = join(path, "repo/scripts/ratchet");
    mkdirSync(bin); mkdirSync(scripts, { recursive: true });
    mkdirSync(join(path, "repo/.git"));
    for (const file of ["live-rows.sh", "table.mjs"]) copyFileSync(join(here, file), join(scripts, file));
    const head = "c".repeat(40), base = "b".repeat(40);
    const row = { id: "installed-skill-parity", metric: "candidate parity", kind: "real", runner: "live",
      direction: "pass", ceiling: true, command: "true", bug_sha: base, fix_sha: head };
    writeFileSync(join(scripts, "rows.json"), JSON.stringify({ schema: 1, rows: [row] }));
    writeFileSync(join(path, "base-rows.json"), JSON.stringify({ schema: 1, rows: [{ ...row, metric: "old parity" }] }));
    writeFileSync(join(path, "results.json"), JSON.stringify({ head_sha: head, results: { [row.id]: true } }));
    writeFileSync(join(path, "body.md"), body);
    const stub = (name, text) => writeFileSync(join(bin, name), `#!/usr/bin/env bash\nset -euo pipefail\n${text}\n`, { mode: 0o755 });
    stub("git", `
      if [ "$1" = -C ]; then shift 2; fi
      case "$1" in
        rev-parse)
          case "$2" in
            --git-common-dir) echo "$FIXTURE/repo/.git" ;;
            *^1) echo "$FIXTURE_BASE" ;;
            --show-toplevel) echo "$FIXTURE/repo" ;;
            *) echo "$FIXTURE_HEAD" ;;
          esac ;;
        cat-file) ;;
        show) cat "$FIXTURE/base-rows.json" ;;
        *) echo "unexpected git: $*" >&2; exit 1 ;;
      esac`);
    stub("python3", ":");
    stub("node", `
      case "$1" in
        */run-rows.mjs)
          touch "$FIXTURE/rows-invoked"
          while [ "$1" != --out ]; do shift; done
          cp "$FIXTURE/results.json" "$2" ;;
        */table.mjs)
          printf '%s\\n' "$@" > "$FIXTURE/table-args"
          exec "$REAL_NODE" "$@" ;;
        *) exit 1 ;;
      esac`);
    stub("gh", `
      printf '%s ' "$@" >> "$FIXTURE/gh-calls"; printf '\\n' >> "$FIXTURE/gh-calls"
      case "$1 $2" in
        'pr view') echo "$FIXTURE_HEAD fixture-branch" ;;
        'api repos/EtanHey/golems/pulls/763')
          [ "$BODY_FETCH_FAIL" = 0 ] || exit 1
          cat "$FIXTURE/body.md" ;;
        'api user') echo EtanHey ;;
        'api --paginate') echo '[]' ;;
        'api --method') cat > "$FIXTURE/posted.json" ;;
        *) echo "unexpected gh: $*" >&2; exit 1 ;;
      esac`);
    const invoke = (fail = "0") => spawnSync("bash", [join(scripts, "live-rows.sh"), "--merged-pr", "763",
      "--lease-pr", "777", "--lease-repo", path], { encoding: "utf8", env: { ...process.env,
        PATH: `${bin}:${process.env.PATH}`, FIXTURE: path, FIXTURE_HEAD: head, FIXTURE_BASE: base,
        REAL_NODE: execFileSync("which", ["node"], { encoding: "utf8" }).trim(), BODY_FETCH_FAIL: fail } });
    return { path, invoke };
  }

  for (const ruled of [true, false]) {
    test(`loosened live row with merged PR ruling=${ruled} posts ok=${ruled}`, () => {
      const body = ruled ? "ratchet-loosen: installed-skill-parity lead approved candidate parity\n" : "No ruling\n";
      const f = fixture(body), out = f.invoke();
      expect(out.status).toBe(ruled ? 0 : 1);
      const posted = JSON.parse(readFileSync(join(f.path, "posted.json"), "utf8")).body;
      expect(posted).toContain(`"ok":${ruled}`);
      expect(posted).toContain('"real_pass":1,"real_total":1');
      expect(posted).toContain("metric changed");
      const args = readFileSync(join(f.path, "table-args"), "utf8").trim().split("\n");
      const bodyPath = args[args.indexOf("--pr-body-file") + 1];
      expect(bodyPath.endsWith("/pr-body.md")).toBe(true);
      expect(readFileSync(bodyPath, "utf8")).toBe(body);
      const calls = readFileSync(join(f.path, "gh-calls"), "utf8");
      expect(calls).toContain("api repos/EtanHey/golems/pulls/763 --jq .body");
      expect(calls).toContain("POST repos/EtanHey/golems/issues/763/comments");
    });
  }

  test("merged PR body fetch failure refuses before rows, table or posting", () => {
    const f = fixture("ratchet-loosen: installed-skill-parity approved\n"), out = f.invoke("1");
    expect(out.status).toBe(2);
    expect(out.stderr).toContain("refusing to post");
    for (const file of ["rows-invoked", "table-args", "posted.json"]) expect(existsSync(join(f.path, file))).toBe(false);
    expect(readFileSync(join(f.path, "gh-calls"), "utf8")).not.toContain("api --method");
  });
});
