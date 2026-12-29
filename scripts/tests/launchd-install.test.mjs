import { describe, expect, test } from "bun:test";
import { accessSync, constants, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, utimesSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { readPlist } from "../../launchd/job-status.mjs";
import { nodePath, realNode } from "./lib/node-home.mjs";

const repoRoot = resolve(import.meta.dir, "../..");
// Retired jobs are booted out and their plists removed on install and uninstall (the agent-browser
// reaper was dropped on 2026-11-01, so Macs that installed it get it removed; the disk keeper replaced disk-guard).
const retiredLabels = ["com.golemszikaron.briefing", "com.golems.agent-browser-reap", "com.golems.disk-guard"];
const activeLabels = ["com.golems.worktree-gc", "com.golems.marketplace-gc", "com.golems.disk-keeper"];
const labels = [...retiredLabels, ...activeLabels];
const domain = `gui/${process.getuid()}`;
const keeperHelpers = ["guarded-remove", "lib/worktree-gc-state.py"];

function stageKeeper(home, release = "complete") {
  if (release === "missing") return;
  for (const name of ["fleet/disk-keeper.py", "lib/trim-build-output-names.txt"]) {
    if (release === "incomplete" && name.startsWith("lib/")) continue;
    const file = join(home, ".golems/current/scripts", name);
    mkdirSync(resolve(file, ".."), { recursive: true });
    writeFileSync(file, readFileSync(join(repoRoot, "scripts", name)));
  }
  // Runtime helpers must be present, but preflight must never run them.
  for (const name of keeperHelpers) {
    if (release === name) continue;
    const file = join(home, ".golems/current/scripts", name);
    mkdirSync(resolve(file, ".."), { recursive: true });
    writeFileSync(file, 'raise SystemExit("unexpected runtime helper execution")\n');
  }
}

function runInstaller({ loaded = false, failBootstrap = "", failBootout = false, uninstall = false, unloadDelay = 0, prefixOnly = false, keeper, release, single = false } = {}, check) {
  const scratch = mkdtempSync(join(tmpdir(), "golems-launchd-install-"));
  const bin = join(scratch, "bin");
  const home = join(scratch, "home");
  const agents = join(home, "Library/LaunchAgents");
  const log = join(scratch, "launchctl.log");
  mkdirSync(bin);
  mkdirSync(agents, { recursive: true });
  // The OAuth helper invokes /bin/launchctl directly: never execute it in this fixture.
  writeFileSync(join(bin, "node"), '#!/bin/bash\nif [[ $1 == *named-program.mjs || $1 == *job-app-program.mjs || $1 == *install-lock.mjs ]]; then exec "$REAL_NODE" "$@"; fi\nprintf "%s\\n" "$2" >> "$NODE_LOG"\n', { mode: 0o755 });
  // This fixture tests lifecycle ordering on every OS. Native plist validation
  // is covered by the separate macOS rendering tests, not this command stub.
  writeFileSync(join(bin, "plutil"), '#!/bin/bash\nprintf "%s\\n" "$*" >> "$PLUTIL_LOG"\n[[ "$1" == -lint && -f "$2" ]] && grep -q "<plist" "$2"\n', { mode: 0o755 });
  writeFileSync(join(bin, "launchctl"), `#!/bin/bash
printf '%s\\n' "$*" >> "$LAUNCHCTL_LOG"
case "$1" in
  list) if [[ "$PREFIX_ONLY" == 1 ]]; then printf '%s\\n' 'com.golemszikaron.briefing.extra' 'com.golems.worktree-gc.extra'; elif [[ "$LOADED" == 1 ]]; then printf '%s\\n' '${labels.join("' '")}'; fi ;;
  print)
    [[ "$PREFIX_ONLY" != 1 ]] || exit 1
    [[ "$LOADED" == 1 ]] || exit 1
    state="$LAUNCHCTL_LOG.$(basename "$2")"
    [[ -f "$state" ]] || exit 0
    remaining=$(cat "$state")
    [[ "$remaining" -gt 0 ]] || exit 1
    echo "$((remaining - 1))" > "$state"
    ;;
  bootout)
    echo "$UNLOAD_DELAY" > "$LAUNCHCTL_LOG.$(basename "$2")"
    [[ "$FAIL_BOOTOUT" != 1 ]] ;;
  bootstrap)
    state="$LAUNCHCTL_LOG.$(basename "$3" .plist)"
    if [[ -f "$state" && $(cat "$state") -gt 0 ]]; then exit 5; fi
    [[ "$3" != *"$FAIL_BOOTSTRAP.plist" ]] ;;
  load|unload) exit 0 ;;
  *) exit 99 ;;
esac
`, { mode: 0o755 });
  // Fail if a loaded job's plist is removed before bootout has completed.
  writeFileSync(join(bin, "rm"), `#!/bin/bash
if [[ "$1" == *.plist.prev.?????? ]]; then
  # A backup, unlike the retired plist below, goes away after a successful bootstrap.
  grep -qxF "bootstrap ${domain} \${1%.prev.*}" "$LAUNCHCTL_LOG" || exit 87
  exec /bin/rm "$1"
fi
printf '%s\\n' "rm $*" >> "$LAUNCHCTL_LOG"
if [[ "$LOADED" == 1 && "$PREFIX_ONLY" != 1 ]]; then
  state="$LAUNCHCTL_LOG.$(basename "$1" .plist)"
  [[ -f "$state" && $(cat "$state") == 0 ]] || exit 88
fi
/bin/rm "$@"
`, { mode: 0o755 });
  for (const label of labels) writeFileSync(join(agents, `${label}.plist`), "old definition");
  if (keeper) {
    mkdirSync(join(home, ".golems/ratchet"), { recursive: true });
    writeFileSync(join(home, ".golems/ratchet/relay.json"), JSON.stringify({ diskKeeper: keeper }));
  }

  try {
    if (!uninstall) stageKeeper(home, release);
    const command = single ? [join(repoRoot, "launchd/install-job.sh"), "com.golems.disk-keeper"]
      : [join(repoRoot, "launchd/install.sh"), ...(uninstall ? ["--uninstall"] : [])];
    const result = Bun.spawnSync(["bash", ...command], {
      cwd: repoRoot,
      env: {
        HOME: home, PATH: `${bin}:${process.env.PATH}`,
        REAL_NODE: realNode, LAUNCHCTL_LOG: log, NODE_LOG: join(scratch, "node.log"), PLUTIL_LOG: join(scratch, "plutil.log"),
        LOADED: loaded ? "1" : "0", PREFIX_ONLY: prefixOnly ? "1" : "0", FAIL_BOOTSTRAP: failBootstrap || "no-such-label",
        FAIL_BOOTOUT: failBootout ? "1" : "0", UNLOAD_DELAY: String(unloadDelay),
        // Native plist/signing commands fail as on the Linux runner, on every OS: the synthetic-HOME
        // wrapper route must never need them (Codex r1 of #1439).
        NODE_OPTIONS: `--import=${pathToFileURL(join(repoRoot, "scripts/tests/lib/no-native-plist.mjs")).href}`,
        NO_NATIVE_LOG: join(scratch, "native.log"),
      },
      stdout: "pipe", stderr: "pipe",
    });
    expect(existsSync(join(scratch, "native.log")) ? readFileSync(join(scratch, "native.log"), "utf8") : "", "no native plist call on the wrapper route").toBe("");
    check({
      result, agents,
      calls: existsSync(log) ? readFileSync(log, "utf8").trim().split("\n") : [],
      helperAction: existsSync(join(scratch, "node.log")) ? readFileSync(join(scratch, "node.log"), "utf8").trim() : "",
      lintCalls: existsSync(join(scratch, "plutil.log")) ? readFileSync(join(scratch, "plutil.log"), "utf8").trim().split("\n") : [],
    });
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
}

const timedLabel = "com.golems.marketplace-gc";
// A print consumes one scripted observation. Keep the loaded bytes separate
// from the file on disk so an unload without a successful replacement is visible.
function timedInstall({ states, rival, batch = false, label = timedLabel, failFirst = "" }, check) {
  const home = mkdtempSync(join(tmpdir(), "golems-timed-"));
  try {
    const bin = join(home, "bin"), agents = join(home, "Library/LaunchAgents");
    const installed = join(agents, label + ".plist");
    const original = `<plist><dict><key>Label</key><string>${label}</string>
      <key>ProgramArguments</key><array><string>${bin}/old</string></array>
      <key>StartInterval</key><integer>60</integer></dict></plist>`;
    mkdirSync(bin);
    mkdirSync(agents, { recursive: true });
    stageKeeper(home);
    writeFileSync(installed, original);
    writeFileSync(join(home, "loaded"), original);
    writeFileSync(join(home, "states"), states.join("\n") + "\n");
    const stub = (name, script) => writeFileSync(join(bin, name), "#!/bin/bash\n" + script, { mode: 0o755 });
    stub("old", "exit 0");
    if (failFirst === "publish") stub("mv", `
      if [[ "$1" == *"/$LABEL.plist.candidate" ]]; then
        cp "$1" "$HOME/failed"
        exit 1
      fi
      exec /bin/mv "$@"`);
    // Never run the OAuth installer, which uses an absolute launchctl path.
    stub("node", `case "$1" in
      */install-google-drive-oauth-guard.mjs) exit 0 ;;
      */job-app-program.mjs|*/install-lock.mjs) exec "$REAL_NODE" "$@" ;;
      *) exit 99 ;;
    esac`);
    stub("plutil", `case "$1" in
      -lint) [[ -s "$2" ]] ;;
      -type) [[ "$2" == StartInterval ]] && echo integer ;;
      *) exit 1 ;;
    esac`);
    stub("launchctl", `
      case "$1" in
        print)
          [[ "$2" == */"$LABEL" && -f "$HOME/loaded" ]] || exit 1
          read -r state < "$HOME/states" || state=idle
          sed '1d' "$HOME/states" > "$HOME/next" && mv "$HOME/next" "$HOME/states"
          echo "$state" > "$HOME/last"
          echo "state = $state" ;;
        bootout)
          [[ "$2" == */"$LABEL" ]] || exit 99
          echo "bootout $(cat "$HOME/last")" >> "$HOME/events"
          rm "$HOME/loaded" ;;
        bootstrap)
          [[ "$3" == */"$LABEL.plist" ]] || exit 0
          [[ ! -f "$HOME/loaded" ]] || exit 5
          echo bootstrap >> "$HOME/events"
          if [[ -n "$FAIL_FIRST" && ! -e "$HOME/failed" ]]; then
            cp "$3" "$HOME/failed"
            if [[ "$FAIL_FIRST" == partial ]]; then cp "$3" "$HOME/loaded"; fi
            if [[ "$RIVAL" == uninstall ]]; then
              RIVAL= bash launchd/install.sh --uninstall > "$HOME/rival" 2>&1
              echo "$?" >> "$HOME/rival"
            fi
            exit 5
          fi
          cp "$3" "$HOME/loaded" ;;
        *) exit 99 ;;
      esac`);
    // Suspend A at its first wait. Run B to completion before A may resume.
    stub("sleep", `
      echo "wait $1" >> "$HOME/events"
      if [[ -n "$RIVAL" && ! -e "$HOME/rival" ]]; then
        if [[ "$RIVAL" == batch ]]; then
          RIVAL= bash launchd/install.sh
        else
          RIVAL= bash launchd/install-job.sh "$LABEL"
        fi > "$HOME/rival" 2>&1
        echo "$?" >> "$HOME/rival"
      fi`);
    const command = batch ? ["launchd/install.sh"] : ["launchd/install-job.sh", label];
    const result = Bun.spawnSync(["bash", ...command], {
      cwd: repoRoot, env: { HOME: home, PATH: `${bin}:${nodePath}`, LABEL: label, REAL_NODE: realNode, RIVAL: rival ?? "", FAIL_FIRST: failFirst },
      stdout: "pipe", stderr: "pipe",
    });
    const read = name => existsSync(join(home, name)) ? readFileSync(join(home, name), "utf8") : "";
    check({ result, original, installed: readFileSync(installed, "utf8"), loaded: read("loaded"),
      events: read("events").trim().split("\n"), contender: read("rival"), failed: read("failed") });
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
}

test("batch uninstall cannot claim success during installer rollback", () => {
  timedInstall({ states: ["idle"], failFirst: "partial", rival: "uninstall" }, ({ result, installed, loaded, original, contender }) => {
    expect(result.exitCode).toBe(1);
    expect(loaded).toBe(original);
    expect(installed).toBe(original);
    expect(contender, "uninstall succeeded before rollback put the job back").toContain(`another install holds ${timedLabel}`);
    expect(contender.trim().endsWith("\n1")).toBe(true);
    expect(contender).not.toContain("Uninstalled!");
  });
}, 30000);

for (const rival of ["single", "batch"]) {
  test(`same-label install keeps a loaded executable when racing ${rival}`, () => {
    timedInstall({ states: ["running", "idle"], rival }, ({ result, installed, loaded, contender, events }) => {
      expect(events[0]).toBe("wait 1");
      expect(contender).not.toBe("");
      expect(loaded, "racing installers left the label unloaded").toBe(installed);
      const job = readPlist(loaded);
      expect(job.Label).toBe(timedLabel);
      expect(job.StartInterval).toBe(3600);
      accessSync(job.ProgramArguments[0], constants.X_OK);
      expect(result.exitCode, result.stderr.toString()).toBe(0);
      expect(contender).toContain(`another install holds ${timedLabel}`);
      expect(events).toEqual(["wait 1", "bootout idle", "bootstrap"]);
    });
  }, 30000);
}

for (const busy of [2, 121]) {
  test(`batch install protects a running finite job (${busy})`, () => {
    timedInstall({ batch: true, states: Array(busy).fill("running") }, ({ result, original, installed, loaded, events }) => {
      expect(events, "batch installer interrupted a running job").not.toContain("bootout running");
      const waits = Array(Math.min(busy, 120)).fill("wait 1");
      if (busy > 120) {
        expect(result.exitCode).toBe(1);
        expect(result.stderr.toString()).toContain(`${timedLabel} still running after 120 seconds, leaving it loaded`);
        expect(result.stdout.toString()).not.toContain("Installed!");
        expect(events).toEqual(waits);
        expect(installed).toBe(original);
        expect(loaded).toBe(original);
      } else {
        expect(result.exitCode, result.stderr.toString()).toBe(0);
        expect(events).toEqual([...waits, "bootout idle", "bootstrap"]);
        expect(loaded).toBe(installed);
        expect(readPlist(loaded).StartInterval).toBe(3600);
      }
    });
  }, 30000);
}

for (const busy of [2, 121]) {
  test(`finite job starts between idle check and bootout (${busy})`, () => {
    timedInstall({ states: ["idle", ...Array(busy).fill("running"), "idle"] }, ({ result, original, installed, loaded, events }) => {
      expect(events, "ignored the final running observation").not.toContain("bootout running");
      if (busy > 120) {
        expect(result.exitCode).toBe(1);
        expect(result.stderr.toString()).toContain("leaving it loaded");
        expect(events).toEqual(Array(120).fill("wait 1"));
        expect(loaded).toBe(original);
        expect(installed).toBe(original);
      } else {
        expect(result.exitCode, result.stderr.toString()).toBe(0);
        expect(events).toEqual(["wait 1", "wait 1", "bootout idle", "bootstrap"]);
        expect(loaded).toBe(installed);
        expect(readPlist(loaded).StartInterval).toBe(3600);
      }
    });
  }, 30000);
}

describe("launchd installer lifecycle (stubbed launchctl)", () => {
  for (const failFirst of ["absent", "partial", "publish"]) {
    test(`failed reinstall restores the only loaded keeper (${failFirst})`, () => {
      const label = "com.golems.disk-keeper";
      timedInstall({ batch: true, label, failFirst, states: ["idle"] }, ({ result, original, installed, loaded, failed, events }) => {
        expect(result.exitCode).not.toBe(0);
        expect(result.stdout.toString()).not.toContain("Installed!");
        expect(readPlist(failed).StartInterval).toBe(1800);
        expect(loaded === original, "lost the only loaded keeper after bootstrap failure").toBe(true);
        expect(installed).toBe(original);
        expect(events).toEqual(["bootout idle", ...(failFirst === "publish" ? [] : ["bootstrap"]),
          ...(failFirst === "partial" ? ["bootout idle"] : []), "bootstrap"]);
      });
    }, 30000);
  }

  for (const single of [false, true]) {
    for (const missing of keeperHelpers) {
      test(`keeper preflight stops before retirement without ${missing} (single=${single})`, () => {
        runInstaller({ loaded: true, single, release: missing }, ({ result, agents, calls, helperAction }) => {
          expect(calls.length, "contacted launchd with an incomplete keeper release").toBe(0);
          expect(result.exitCode).toBe(1);
          expect(result.stderr.toString()).toContain(missing);
          expect(helperAction).toBe("");
          for (const label of ["com.golems.disk-keeper", "com.golems.disk-guard"]) {
            expect(readFileSync(join(agents, label + ".plist"), "utf8")).toBe("old definition");
          }
        });
      }, 30000);
    }

    test(`keeper preflight preserves loaded jobs for a missing or incomplete release (single=${single})`, () => {
      for (const release of ["missing", "incomplete"]) {
        runInstaller({ loaded: true, single, release }, ({ result, agents, calls, helperAction }) => {
          expect(result.exitCode).not.toBe(0);
          expect(result.stderr.toString()).toContain("install a release with a working disk keeper");
          expect(calls).toEqual([]);
          expect(helperAction).toBe("");
          expect(readFileSync(join(agents, "com.golems.disk-guard.plist"), "utf8")).toBe("old definition");
        });
      }
    }, 30000);
  }

  test("failed keeper bootstrap leaves the old monitor loaded", () => {
    runInstaller({ loaded: true, failBootstrap: "com.golems.disk-keeper" }, ({ result, agents, calls }) => {
      expect(result.exitCode).not.toBe(0);
      expect(result.stderr.toString()).toContain("Failed to bootstrap com.golems.disk-keeper");
      expect(calls).not.toContain(`bootout ${domain}/com.golems.disk-guard`);
      expect(readFileSync(join(agents, "com.golems.disk-guard.plist"), "utf8")).toBe("old definition");
    });
  }, 30000);

  test("install removes the stale briefing agent and never bootstraps it", () => {
    runInstaller({ loaded: true }, ({ result, agents, calls }) => {
      const label = "com.golemszikaron.briefing";
      expect(result.exitCode, result.stderr.toString()).toBe(0);
      expect(calls).toContain(`bootout ${domain}/${label}`);
      expect(existsSync(join(agents, `${label}.plist`))).toBe(false);
      expect(calls.some((call) => call.startsWith("bootstrap ") && call.endsWith(`${label}.plist`))).toBe(false);
    });
  });

  test("installs the named hourly marketplace job from the same pin as the nightly job", () => {
    runInstaller({}, ({ result, agents, calls }) => {
      const label = "com.golems.marketplace-gc";
      const file = join(agents, `${label}.plist`);
      const home = resolve(agents, "../..");
      expect(result.exitCode, result.stderr.toString()).toBe(0);
      expect(calls).toContain(`bootstrap ${domain} ${file}`);
      const plist = readFileSync(file, "utf8");
      expect(plist).toMatch(/<key>StartInterval<\/key>\s*<integer>3600<\/integer>/);
      expect(plist).toContain(join(home, ".local/lib/golems/Golems Marketplace Cleanup"));
      expect(plist).toContain(join(home, "Gits/golems/.worktrees/hooks-live/scripts/marketplace-gc-hourly.sh"));
      expect(plist).not.toContain("<key>StartCalendarInterval</key>");
    });
  });

  test("installs the disk keeper from the installed release, every 30 minutes, with its log directory", () => {
    runInstaller({}, ({ result, agents, calls }) => {
      const file = join(agents, "com.golems.disk-keeper.plist");
      const home = resolve(agents, "../..");
      expect(result.exitCode, result.stderr.toString()).toBe(0);
      expect(calls).toContain(`bootstrap ${domain} ${file}`);
      const plist = readFileSync(file, "utf8");
      expect(plist).toMatch(/<key>StartInterval<\/key>\s*<integer>1800<\/integer>/);
      // It takes no heavy slot, so it must stay out of the way of real work.
      expect(plist).toMatch(/<key>ProcessType<\/key>\s*<string>Background<\/string>/);
      expect(plist).toMatch(/<key>LowPriorityIO<\/key>\s*<true\/>/);
      expect(plist).toContain(`<string>${join(home, ".golems/current/scripts/fleet/disk-keeper.py")}</string>`);
      expect(plist).not.toContain(repoRoot);
      expect(existsSync(join(home, ".golems/fleet"))).toBe(true);
    });
  });

  test("installing the disk keeper alone also retires the job it replaced, and the installer prints the real interval", () => {
    const scratch = mkdtempSync(join(tmpdir(), "golems-launchd-upgrade-"));
    try {
      const bin = join(scratch, "bin"), home = join(scratch, "home"), agents = join(home, "Library/LaunchAgents");
      mkdirSync(bin);
      mkdirSync(agents, { recursive: true });
      const loaded = join(scratch, "loaded"), old = "com.golems.disk-guard";
      writeFileSync(loaded, `${old}\n`);
      writeFileSync(join(agents, `${old}.plist`), "old definition");
      writeFileSync(join(bin, "launchctl"), `#!/bin/sh
name=$(basename "\${3:-$2}" .plist)
case "$1" in
  print) grep -qx "$name" '${loaded}' || exit 1
    if [ "$name" = com.golems.disk-guard ]; then echo "state = running"; fi ;;
  bootout) grep -vx "$name" '${loaded}' > '${loaded}.new'; mv '${loaded}.new' '${loaded}' ;;
  bootstrap) echo "$name" >> '${loaded}' ;;
esac
`, { mode: 0o755 });
      writeFileSync(join(bin, "plutil"), "#!/bin/sh\nexit 0\n", { mode: 0o755 });
      writeFileSync(join(bin, "sleep"), "#!/bin/sh\nexit 1\n", { mode: 0o755 });
      stageKeeper(home);
      const env = { HOME: home, PATH: `${bin}:${nodePath}`, NODE_BIN: realNode };
      const result = Bun.spawnSync(["bash", join(repoRoot, "launchd/install-job.sh"), "com.golems.disk-keeper"], { env, stdout: "pipe", stderr: "pipe" });
      expect(result.exitCode, result.stderr.toString()).toBe(0);
      expect(readFileSync(loaded, "utf8")).toBe("com.golems.disk-keeper\n");
      expect(existsSync(join(agents, `${old}.plist`))).toBe(false);
      expect(existsSync(join(agents, "com.golems.disk-keeper.plist"))).toBe(true);
    } finally {
      rmSync(scratch, { recursive: true, force: true });
    }
    runInstaller({ keeper: { intervalMinutes: 45 } }, ({ result, agents }) => {
      expect(result.exitCode, result.stderr.toString()).toBe(0);
      expect(readFileSync(join(agents, "com.golems.disk-keeper.plist"), "utf8")).toContain("<integer>2700</integer>");
      expect(result.stdout.toString()).toContain("disk-keeper.py): every 45 minutes");
    });
  }, 20000);

  const plist = (body) => `<?xml version="1.0"?>\n<!DOCTYPE plist PUBLIC "x" "y">\n<plist version="1.0">\n<dict>\n<key>Label</key>\n${body}\n</dict>\n</plist>\n`;
  const label = "<string>a &amp; b</string>";
  test("a plist must end after exactly one complete root", () => {
    expect(() => readPlist(plist(label).replace("</plist>", ""))).toThrow("missing closing plist tag");
    expect(() => readPlist(plist(label) + "<dict/>")).toThrow("unexpected content after plist");
  });
  for (const comment of ["<!-- plain -->", "<!-- <key>Nice</key><integer>1</integer> -->", "<!-- <string>other</string> -->",
    "<!-- </dict></plist> -->", "<!--\n<dict>\n-->", "<!-- a > b -- <!-- c -->", "<!-- <?xml ?> <!DOCTYPE x> -->"]) {
    test(`a plist reads the same with the comment ${JSON.stringify(comment)}`, () => {
      for (const body of [`${comment}${label}`, `${label}\n${comment}`]) expect(readPlist(plist(body))).toEqual({ Label: "a & b" });
      expect(readPlist(`${comment}${plist(label)}${comment}`)).toEqual({ Label: "a & b" });
    });
  }

  for (const [what, body] of [["never ends", `<!-- ${label}`], ["never ends, after the value", `${label}<!--`],
    ["left its end behind", `${label} -->`], ["is cut in two", `<!<!-- x -->-- ${label}`],
    ["is inside a string", "<string>a<!-- x -->b</string>"], ["is inside an integer", "<integer>1<!-- x -->0</integer>"]]) {
    test(`a plist with a comment that ${what} is an error`, () => {
      expect(() => readPlist(plist(body))).toThrow();
    });
  }

  for (const kind of ["program", "script"]) {
    test(`job status rejects a directory as the ${kind}`, () => {
      const home = mkdtempSync(join(tmpdir(), "job-status-"));
      try {
        const agents = join(home, "Library/LaunchAgents");
        mkdirSync(agents, { recursive: true });
        writeFileSync(join(home, "launchctl"), "#!/bin/sh\nexit 0\n", { mode: 0o755 });
        const program = join(home, "program"), script = join(home, "script");
        const plist = join(agents, "example.plist");
        writeFileSync(plist, `<plist><dict><key>ProgramArguments</key><array><string>${program}</string><string>${script}</string></array></dict></plist>`);
        const status = () => Bun.spawnSync([realNode, join(repoRoot, "launchd/job-status.mjs"), "example", plist],
          { env: { HOME: home, PATH: home }, stdout: "pipe", stderr: "pipe" });
        writeFileSync(program, "", { mode: 0o755 });
        writeFileSync(script, "");
        expect(status().exitCode).toBe(0);
        const bad = join(home, kind);
        rmSync(bad);
        mkdirSync(bad);
        const result = status();
        expect(result.exitCode).toBe(1);
        expect(result.stdout.toString()).toContain(`its ${kind} is not a file: ${bad}`);
      } finally {
        rmSync(home, { recursive: true, force: true });
      }
    }, 15000);
  }

  test("linked checkout status helper reports every missing job", () => {
    const home = mkdtempSync(join(tmpdir(), "linked-status-"));
    try {
      const linked = join(home, "linked checkout");
      symlinkSync(repoRoot, linked, "dir");
      mkdirSync(join(home, "Library/LaunchAgents"), { recursive: true });
      writeFileSync(join(home, "launchctl"), "#!/bin/sh\nexit 1\n", { mode: 0o755 });
      const rows = activeLabels.map(label => {
        const result = Bun.spawnSync([realNode, join(linked, "launchd/job-status.mjs"), label, join(linked, "launchd", label + ".plist")],
          { env: { HOME: home, PATH: home }, stdout: "pipe", stderr: "pipe" });
        return [result.exitCode, result.stdout.toString().trim()];
      });
      expect(rows, "linked checkout skipped job status").toEqual(activeLabels.map(label => [1, `${label}: not installed`]));
    } finally {
      rmSync(home, { recursive: true, force: true });
    }
  });

  test("linked checkout status checks all active jobs through install.sh", () => {
    const home = mkdtempSync(join(tmpdir(), "linked-installer-"));
    try {
      const linked = join(home, "linked checkout"), bin = join(home, "bin");
      symlinkSync(repoRoot, linked, "dir");
      mkdirSync(join(home, "Library/LaunchAgents"), { recursive: true });
      mkdirSync(bin);
      writeFileSync(join(bin, "launchctl"), "#!/bin/sh\nexit 1\n", { mode: 0o755 });
      const result = Bun.spawnSync(["bash", join(linked, "launchd/install.sh"), "--status"], {
        env: { HOME: home, TMPDIR: home, PATH: `${bin}:${nodePath}` }, stdout: "pipe", stderr: "pipe",
      });
      expect(result.stdout.toString().trim().split("\n"), "linked installer skipped job status")
        .toEqual(activeLabels.map(label => `${label}: not installed`));
      expect(result.exitCode).toBe(1);
    } finally {
      rmSync(home, { recursive: true, force: true });
    }
  }, 15000);

  test("--status names a missing, drifted, scriptless or unloaded job and changes nothing", () => {
    const scratch = mkdtempSync(join(tmpdir(), "golems-launchd-status-"));
    try {
      const bin = join(scratch, "bin"), home = join(scratch, "home"), agents = join(home, "Library/LaunchAgents");
      mkdirSync(bin);
      mkdirSync(agents, { recursive: true });
      const log = join(scratch, "launchctl.log"), loaded = join(scratch, "loaded");
      // print answers for the labels in `loaded`; list is launchd's table of pid, last exit status and label.
      writeFileSync(join(bin, "launchctl"), `#!/bin/sh\necho "$1" >> '${log}'\ntouch '${loaded}'\nif [ "$1" = list ]; then sed 's/^/-\t3\t/' '${loaded}'; exit 0; fi\n[ "$1" = print ] && grep -qx "$(basename "$2")" '${loaded}'\n`, { mode: 0o755 });
      const env = { HOME: home, PATH: `${bin}:${nodePath}` };
      const status = () => {
        const result = Bun.spawnSync(["bash", join(repoRoot, "launchd/install.sh"), "--status"], { env, stdout: "pipe", stderr: "pipe" });
        return { code: result.exitCode, jobs: Object.fromEntries(result.stdout.toString().trim().split("\n").map((line) => line.split(/: (.*)/s))) };
      };
      expect(status()).toEqual({ code: 1, jobs: Object.fromEntries(activeLabels.map((label) => [label, "not installed"])) });

      const program = join(scratch, "Named App");
      writeFileSync(program, "", { mode: 0o755 });
      const install = (label) => {
        const file = join(agents, `${label}.plist`);
        expect(Bun.spawnSync(["bash", join(repoRoot, "launchd/render-plist.sh"), join(repoRoot, `launchd/${label}.plist`), file], { env }).exitCode).toBe(0);
        // The installer names the program after the job and adds the app's bundle id: neither is drift.
        const text = readFileSync(file, "utf8").replace(/(<array>\s*<string>)[^<]*/, `$1${program}`)
          .replace("<key>Label</key>", "<key>AssociatedBundleIdentifiers</key><array><string>x.app</string></array><key>Label</key>");
        writeFileSync(file, text);
        const script = text.match(/<string>([^<]*\/scripts\/[^<]*)<\/string>/)[1];
        mkdirSync(resolve(script, ".."), { recursive: true });
        writeFileSync(script, "");
        return { file, script };
      };
      const installed = Object.fromEntries(activeLabels.map((label) => [label, install(label)]));
      for (const problem of Object.values(status().jobs)) expect(problem).toStartWith("not loaded (");
      writeFileSync(loaded, `${activeLabels.join("\n")}\n`);
      const { file, script } = installed["com.golems.disk-keeper"];
      const keeperLog = join(home, ".golems/fleet/disk-keeper.log");
      mkdirSync(resolve(keeperLog, ".."), { recursive: true });
      writeFileSync(keeperLog, "one line");
      utimesSync(keeperLog, new Date("2026-01-02T03:04:05Z"), new Date("2026-01-02T03:04:05Z"));
      const healthy = status();
      expect(healthy.code).toBe(0);
      expect(Object.keys(healthy.jobs)).toEqual(activeLabels);
      for (const line of Object.values(healthy.jobs)) expect(line).toMatch(/^ok \(.*, last exit 3\)$/);
      expect(healthy.jobs["com.golems.disk-keeper"]).toBe("ok (last log 2026-01-02T03:04Z, last exit 3)");

      // A comment in the installed plist changes nothing; one that never ends is not "ok".
      const written = readFileSync(file, "utf8");
      writeFileSync(file, written.replace("</plist>", ""));
      expect(status()).toMatchObject({ code: 1, jobs: { "com.golems.disk-keeper": expect.stringContaining("unreadable plist: ") } });
      writeFileSync(file, written.replace("<key>Label</key>", "<!-- <key>Nice</key><integer>1</integer> -->$&"));
      expect(status().jobs["com.golems.disk-keeper"]).toStartWith("ok (");
      writeFileSync(file, written.replace("<key>Label</key>", "<!-- $&"));
      expect(status()).toMatchObject({ code: 1, jobs: { "com.golems.disk-keeper": expect.stringContaining("unreadable plist: ") } });
      writeFileSync(file, written);

      // The job that the disk keeper replaced: its plist, or launchd still knowing it, is a problem of its own.
      const retired = "com.golems.disk-guard";
      writeFileSync(join(agents, `${retired}.plist`), "old definition");
      expect(status()).toMatchObject({ code: 1, jobs: { [retired]: expect.stringContaining("retired, but still installed or loaded") } });
      rmSync(join(agents, `${retired}.plist`));
      writeFileSync(loaded, `${[...activeLabels, retired].join("\n")}\n`);
      expect(status()).toMatchObject({ code: 1, jobs: { [retired]: expect.stringContaining("retired, but still installed or loaded") } });
      writeFileSync(loaded, `${activeLabels.join("\n")}\n`);

      rmSync(script);
      expect(status().jobs["com.golems.disk-keeper"]).toStartWith(`its script is missing: ${script}`);
      writeFileSync(file, readFileSync(file, "utf8").replace("<integer>1800<", "<integer>60<"));
      expect(status().code).toBe(1);
      expect(status().jobs["com.golems.disk-keeper"]).toStartWith("drift: ");
      expect(new Set(readFileSync(log, "utf8").trim().split("\n"))).toEqual(new Set(["print", "list"]));
    } finally {
      rmSync(scratch, { recursive: true, force: true });
    }
  }, 20000);

  test("already loaded labels boot out before bootstrapping the rendered definition", () => {
    runInstaller({ loaded: true }, ({ result, agents, calls, helperAction, lintCalls }) => {
      expect(result.exitCode, result.stderr.toString()).toBe(0);
      expect(helperAction).toBe("install");
      expect(lintCalls).toEqual(activeLabels.flatMap(label => [
        `-lint ${join(agents, `${label}.plist.candidate`)}`, `-lint ${join(agents, `${label}.plist`)}`,
      ]));
      expect(calls.filter((call) => !call.startsWith("print ") && call !== "list")).toEqual([
        ...activeLabels.flatMap((label) => [`bootout ${domain}/${label}`, `bootstrap ${domain} ${join(agents, `${label}.plist`)}`]),
        ...retiredLabels.flatMap((label) => [`bootout ${domain}/${label}`, `rm ${join(agents, `${label}.plist`)}`]),
      ]);
      for (const label of activeLabels) {
        expect(readFileSync(join(agents, `${label}.plist`), "utf8")).toContain(resolve(agents, "../.."));
      }
      expect(result.stdout.toString()).toContain("Installed!");
    });
  });

  test("waits for delayed unload before bootstrapping each label once", () => {
    runInstaller({ loaded: true, unloadDelay: 2 }, ({ result, calls }) => {
      expect(result.exitCode, result.stderr.toString()).toBe(0);
      for (const label of labels) expect(calls.filter((call) => call === `print ${domain}/${label}`)).toHaveLength(5);
      for (const label of activeLabels) expect(calls.filter((call) => call.startsWith("bootstrap ") && call.endsWith(`${label}.plist`))).toHaveLength(1);
      expect(result.stdout.toString()).toContain("Installed!");
    });
  }, 20000);

  test("not loaded labels bootstrap without bootout", () => {
    runInstaller({}, ({ result, agents, calls }) => {
      expect(result.exitCode, result.stderr.toString()).toBe(0);
      expect(calls.filter((call) => !call.startsWith("print ") && call !== "list")).toEqual([
        ...activeLabels.map((label) => `bootstrap ${domain} ${join(agents, `${label}.plist`)}`),
        ...retiredLabels.map((label) => `rm ${join(agents, `${label}.plist`)}`),
      ]);
    });
  });

  for (const label of activeLabels) {
    test(`bootstrap failure for ${label} exits nonzero and never reports Installed!`, () => {
      runInstaller({ failBootstrap: label }, ({ result }) => {
        expect(result.exitCode).not.toBe(0);
        expect(result.stderr.toString()).toContain(label);
        expect(result.stdout.toString()).not.toContain("Installed!");
      });
    });
  }

  test("a label disappearing before bootout does not prevent bootstrap", () => {
    runInstaller({ loaded: true, failBootout: true }, ({ result, calls }) => {
      expect(result.exitCode, result.stderr.toString()).toBe(0);
      expect(calls.filter((call) => call.startsWith("bootstrap "))).toHaveLength(activeLabels.length);
    });
  });

  test("--uninstall waits for bootout before removing each loaded plist", () => {
    runInstaller({ loaded: true, uninstall: true, unloadDelay: 2 }, ({ result, agents, calls, helperAction }) => {
      expect(result.exitCode, result.stderr.toString()).toBe(0);
      expect(helperAction).toBe("uninstall");
      expect(calls).toEqual(labels.flatMap((label) => [
        `print ${domain}/${label}`, `bootout ${domain}/${label}`,
        ...Array(4).fill(`print ${domain}/${label}`),
        `rm ${join(agents, `${label}.plist`)}`,
      ]));
      for (const label of labels) expect(existsSync(join(agents, `${label}.plist`))).toBe(false);
      expect(result.stdout.toString()).toContain("Uninstalled!");
    });
  });

  test("--uninstall retains plists and fails when a label stays loaded after bootout", () => {
    runInstaller({ loaded: true, uninstall: true, unloadDelay: 100 }, ({ result, agents, calls }) => {
      expect(result.exitCode).toBe(1);
      expect(result.stderr.toString()).toContain(`ERROR: ${labels[0]} still loaded after bootout`);
      expect(result.stdout.toString()).not.toContain("Uninstalled!");
      expect(calls.filter((call) => call === `print ${domain}/${labels[0]}`)).toHaveLength(27);
      expect(calls.filter((call) => !call.startsWith("print "))).toEqual([`bootout ${domain}/${labels[0]}`]);
      for (const label of labels) expect(readFileSync(join(agents, `${label}.plist`), "utf8")).toBe("old definition");
    });
  }, 10000);

  for (const prefixOnly of [false, true]) {
    test(`--uninstall removes unloaded labels without bootout (prefix-only jobs: ${prefixOnly})`, () => {
      runInstaller({ uninstall: true, prefixOnly }, ({ result, agents, calls }) => {
        expect(result.exitCode, result.stderr.toString()).toBe(0);
        expect(calls).toEqual(labels.flatMap((label) => [
          `print ${domain}/${label}`, `rm ${join(agents, `${label}.plist`)}`,
        ]));
        for (const label of labels) expect(existsSync(join(agents, `${label}.plist`))).toBe(false);
        expect(result.stdout.toString()).toContain("Uninstalled!");
      });
    });
  }
});
