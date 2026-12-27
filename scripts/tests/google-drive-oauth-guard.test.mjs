import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import {
  access,
  chmod,
  mkdir,
  mkdtemp,
  readFile,
  stat,
  writeFile,
} from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { test } from "node:test";

const TEST_DIR = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(TEST_DIR, "../..");
const GUARD_SOURCE = join(REPO_ROOT, "scripts/google-drive-oauth-guard.mjs");
const INSTALLER = join(REPO_ROOT, "scripts/install-google-drive-oauth-guard.mjs");
const PLIST_TEMPLATE = join(
  REPO_ROOT,
  "launchd/com.golems.google-drive-oauth-guard.plist.in",
);
const LABEL = "com.golems.google-drive-oauth-guard";

async function run(command, args, options = {}) {
  const child = spawn(command, args, {
    cwd: options.cwd ?? REPO_ROOT,
    env: options.env ?? process.env,
    stdio: ["ignore", "pipe", "pipe"],
  });
  const stdout = [];
  const stderr = [];
  child.stdout.on("data", (chunk) => stdout.push(chunk));
  child.stderr.on("data", (chunk) => stderr.push(chunk));
  const exitCode = await new Promise((resolveExit, reject) => {
    child.once("error", reject);
    child.once("close", resolveExit);
  });
  return {
    exitCode,
    stdout: Buffer.concat(stdout).toString("utf8"),
    stderr: Buffer.concat(stderr).toString("utf8"),
  };
}

async function makeVendorFixture(root, { legacyMarker = false } = {}) {
  const vendorDir = join(root, "Gits/orchestrator/vendor/google-drive-mcp");
  const distDir = join(
    vendorDir,
    "node_modules/@piotr-agier/google-drive-mcp/dist",
  );
  await mkdir(distDir, { recursive: true });
  await writeFile(
    join(vendorDir, "apply-patch.mjs"),
    'process.stderr.write("[fixture-patch] applied\\n");\n',
  );
  await writeFile(
    join(vendorDir, "oauth-token-guard.mjs"),
    [
      'export async function preflightRefresh() { return { status: "no-token" }; }',
      'export async function statusReport() { return { exists: false }; }',
      "",
    ].join("\n"),
  );
  await writeFile(join(vendorDir, "launch.sh"), "#!/bin/sh\nexit 0\n", {
    mode: 0o755,
  });
  await writeFile(
    join(distDir, "index.js"),
    [
      "/* GDRIVE_MCP_HEADLESS_AUTH_START_PATCH */",
      "/* GDRIVE_MCP_HEADLESS_AUTH_REQUEST_PATCH */",
      legacyMarker ? "/* GDRIVE_MCP_PORT3000_PREWARM_PATCH */" : "",
      "",
    ].join("\n"),
  );
  return vendorDir;
}

async function makeBrowserSpy(root) {
  const binDir = join(root, "bin");
  const browserLog = join(root, "browser-open.log");
  await mkdir(binDir, { recursive: true });
  await writeFile(
    join(binDir, "open"),
    '#!/bin/sh\nprintf "%s\\n" "$*" >> "$GOOGLE_DRIVE_MCP_BROWSER_SPY_LOG"\n',
    { mode: 0o755 },
  );
  return { binDir, browserLog };
}

test("missing OAuth degrades once and never opens a browser", async () => {
  const root = await mkdtemp(join(tmpdir(), "gdrive-guard-"));
  const vendorDir = await makeVendorFixture(root);
  const { binDir, browserLog } = await makeBrowserSpy(root);
  const result = await run(
    process.execPath,
    [GUARD_SOURCE, "--vendor-dir", vendorDir],
    {
      env: {
        ...process.env,
        HOME: root,
        PATH: `${binDir}:${process.env.PATH}`,
        GOOGLE_DRIVE_MCP_BROWSER_SPY_LOG: browserLog,
      },
    },
  );

  assert.equal(result.exitCode, 2, result.stderr);
  assert.equal(await readFile(browserLog, "utf8").catch(() => ""), "");
  const degraded = result.stderr.match(/^GDRIVE_MCP_BOOT_DEGRADED .+$/gm) ?? [];
  assert.equal(degraded.length, 1, result.stderr);
  assert.deepEqual(
    JSON.parse(degraded[0].slice("GDRIVE_MCP_BOOT_DEGRADED ".length)),
    {
      code: "gdrive_not_authenticated",
      action: `${join(vendorDir, "launch.sh")} auth`,
    },
  );
  assert.doesNotMatch(result.stderr, /Opening your browser|Starting authentication flow/);
});

test("legacy auto-open marker fails the boot guard closed", async () => {
  const root = await mkdtemp(join(tmpdir(), "gdrive-guard-legacy-"));
  const vendorDir = await makeVendorFixture(root, { legacyMarker: true });
  const result = await run(
    process.execPath,
    [GUARD_SOURCE, "--vendor-dir", vendorDir],
    { env: { ...process.env, HOME: root } },
  );

  assert.equal(result.exitCode, 1, result.stderr);
  assert.match(result.stderr, /^GDRIVE_MCP_BOOT_FAILED /m);
  assert.match(result.stderr, /GDRIVE_MCP_PORT3000_PREWARM_PATCH/);
  assert.doesNotMatch(result.stderr, /^GDRIVE_MCP_BOOT_OK /m);
});

test("installer deploys tracked source and a rendered RunAtLoad plist", async () => {
  const home = await mkdtemp(join(tmpdir(), "gdrive-guard-install-"));
  const vendorDir = await makeVendorFixture(home);
  const runtimeDir = join(
    home,
    "Library/Application Support/Golems/google-drive-oauth-guard",
  );
  const legacyRuntimePath = join(runtimeDir, "oauth-boot-guard.mjs");
  await mkdir(runtimeDir, { recursive: true });
  await writeFile(legacyRuntimePath, "legacy untracked runtime\n");
  const result = await run(process.execPath, [
    INSTALLER,
    "install",
    "--home",
    home,
    "--vendor-dir",
    vendorDir,
    "--node-bin",
    process.execPath,
    "--skip-launchctl",
  ]);
  assert.equal(result.exitCode, 0, result.stderr);

  const runtimePath = join(runtimeDir, "google-drive-oauth-guard.mjs");
  const plistPath = join(home, `Library/LaunchAgents/${LABEL}.plist`);
  assert.equal(await readFile(runtimePath, "utf8"), await readFile(GUARD_SOURCE, "utf8"));
  assert.ok((await stat(runtimePath)).mode & 0o111);
  await assert.rejects(access(legacyRuntimePath), { code: "ENOENT" });

  const plist = await readFile(plistPath, "utf8");
  assert.match(plist, /<key>RunAtLoad<\/key>\s*<true\/>/);
  assert.match(plist, /<key>StartInterval<\/key>\s*<integer>300<\/integer>/);
  assert.ok(plist.includes("Golems Drive OAuth Guard</string>"), plist);
  assert.ok((await readFile(join(home, ".local/lib/golems/Golems Drive OAuth Guard"), "utf8")).includes(process.execPath));
  assert.ok(plist.includes(`<string>${runtimePath}</string>`), plist);
  assert.ok(plist.includes(`<string>${vendorDir}</string>`), plist);
  assert.doesNotMatch(plist, /@[A-Z][A-Z0-9_]*@/);
  assert.doesNotMatch(plist, /client_secret|refresh_token|access_token/);
  assert.match(
    result.stdout,
    new RegExp(`launchctl bootstrap gui/${process.getuid()} .*${LABEL}\\.plist`),
  );
});

// Portable (Linux CI too): the installer hands the raw rendered plist to job-app-program.mjs, which keeps
// the named wrapper for a synthetic HOME without running any macOS-only plist or signing command.
test("installer routes the rendered plist through job-app-program.mjs; a synthetic HOME keeps the wrapper with no native command", async () => {
  const home = await mkdtemp(join(tmpdir(), "gdrive-guard-jobapp-"));
  const vendorDir = await makeVendorFixture(home);
  const nativeLog = join(home, "native.log");
  const preload = pathToFileURL(join(REPO_ROOT, "scripts/tests/lib/no-native-plist.mjs")).href;
  const result = await run(process.execPath, [
    "--import", preload, INSTALLER, "install", "--home", home, "--vendor-dir", vendorDir,
    "--node-bin", process.execPath, "--skip-launchctl",
  ], { env: { ...process.env, NO_NATIVE_LOG: nativeLog } });
  assert.equal(result.exitCode, 0, result.stderr);
  assert.match(result.stderr, new RegExp(`job app: ${LABEL.replaceAll(".", "\\.")} skipped \\(HOME is not the account home\\)`));
  await assert.rejects(access(nativeLog), { code: "ENOENT" }, "no native plist or signing command was attempted");
  const plistPath = join(home, `Library/LaunchAgents/${LABEL}.plist`);
  const plist = await readFile(plistPath, "utf8");
  assert.ok(plist.includes(`<string>${join(home, ".local/lib/golems/Golems Drive OAuth Guard")}</string>`), plist);
  await assert.rejects(access(`${plistPath}.candidate`), { code: "ENOENT" }, "the candidate is removed");
});

test("uninstall removes only the installed plist and stable runtime copy", async () => {
  const home = await mkdtemp(join(tmpdir(), "gdrive-guard-uninstall-"));
  const vendorDir = await makeVendorFixture(home);
  const common = [
    "--home",
    home,
    "--vendor-dir",
    vendorDir,
    "--node-bin",
    process.execPath,
    "--skip-launchctl",
  ];
  assert.equal((await run(process.execPath, [INSTALLER, "install", ...common])).exitCode, 0);

  const result = await run(process.execPath, [INSTALLER, "uninstall", ...common]);
  assert.equal(result.exitCode, 0, result.stderr);
  await assert.rejects(
    access(join(home, `Library/LaunchAgents/${LABEL}.plist`)),
    { code: "ENOENT" },
  );
  await assert.rejects(
    access(
      join(
        home,
        "Library/Application Support/Golems/google-drive-oauth-guard/google-drive-oauth-guard.mjs",
      ),
    ),
    { code: "ENOENT" },
  );
  assert.match(
    result.stdout,
    new RegExp(`launchctl bootout gui/${process.getuid()}/${LABEL}`),
  );
});

test("standard launchd installer wires both guard install and uninstall", async () => {
  const installer = await readFile(join(REPO_ROOT, "launchd/install.sh"), "utf8");
  assert.match(
    installer,
    /install-google-drive-oauth-guard\.mjs"\s+uninstall/,
  );
  assert.match(
    installer,
    /install-google-drive-oauth-guard\.mjs"\s+install/,
  );
  assert.match(
    installer,
    /mkdir -p "\$LAUNCH_AGENTS"[\s\S]*install-google-drive-oauth-guard\.mjs"\s+install[\s\S]*for plist/,
  );
  assert.doesNotMatch(await readFile(PLIST_TEMPLATE, "utf8"), /client_secret|refresh_token|access_token/);
});

// ---- Codex r1 of #1440: installer output and failure safety ----
const RUNTIME_REL = "Library/Application Support/Golems/google-drive-oauth-guard";
const preloads = (...names) => names.flatMap((name) => ["--import", pathToFileURL(join(REPO_ROOT, "scripts/tests/lib", name)).href]);

/** A synthetic home with an installed, loaded previous job (current or legacy runtime) and a fake launchd. */
async function seedPreviousJob({ legacy = false } = {}) {
  const home = await mkdtemp(join(tmpdir(), "gdrive-guard-prev-"));
  const vendorDir = await makeVendorFixture(home);
  const runtimeDir = join(home, RUNTIME_REL);
  const runtimePath = join(runtimeDir, "google-drive-oauth-guard.mjs");
  const legacyPath = join(runtimeDir, "oauth-boot-guard.mjs");
  const plistPath = join(home, `Library/LaunchAgents/${LABEL}.plist`);
  await mkdir(runtimeDir, { recursive: true });
  await mkdir(dirname(plistPath), { recursive: true });
  await writeFile(runtimePath, "// OLD RUNTIME\n");
  await chmod(runtimePath, 0o555);
  if (legacy) await writeFile(legacyPath, "// LEGACY RUNTIME\n");
  const target = legacy ? legacyPath : runtimePath;
  await writeFile(plistPath, `<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0">\n<dict>\n\t<key>Label</key>\n\t<string>${LABEL}</string>\n\t<key>ProgramArguments</key>\n\t<array>\n\t\t<string>${process.execPath}</string>\n\t\t<string>${target}</string>\n\t</array>\n\t<!-- previous-job -->\n</dict>\n</plist>\n`);
  const fake = join(home, "fake-launchd");
  await mkdir(fake);
  await writeFile(join(fake, "loaded"), plistPath);
  await writeFile(join(fake, "dump.txt"), "gui/501/x = {\n\tstate = running\n}\n");
  const before = {
    plist: await readFile(plistPath, "utf8"),
    runtime: await readFile(runtimePath, "utf8"),
    legacy: legacy ? await readFile(legacyPath, "utf8") : null,
  };
  return { home, vendorDir, runtimePath, legacyPath, plistPath, fake, before, legacy };
}

async function assertPreviousJobIntact(s) {
  assert.equal(await readFile(s.plistPath, "utf8"), s.before.plist, "previous plist bytes");
  assert.equal(await readFile(s.runtimePath, "utf8"), s.before.runtime, "previous runtime bytes");
  assert.ok((await stat(s.runtimePath)).mode & 0o111, "previous runtime still executable");
  if (s.legacy) assert.equal(await readFile(s.legacyPath, "utf8"), s.before.legacy, "legacy runtime still there");
  await assert.rejects(access(`${s.plistPath}.candidate`), { code: "ENOENT" });
}

const calls = async (fake) => (await readFile(join(fake, "calls.log"), "utf8").catch(() => "")).split("\n").filter(Boolean);

test("a successful install prints a fixed summary, never the launchctl print dump or its environment (portable)", async () => {
  const home = await mkdtemp(join(tmpdir(), "gdrive-guard-summary-"));
  const vendorDir = await makeVendorFixture(home);
  const fake = join(home, "fake-launchd");
  await mkdir(fake);
  await writeFile(join(fake, "dump.txt"), [
    `gui/${process.getuid()}/${LABEL} = {`,
    "\tactive count = 1",
    `\tpath = ${join(home, `Library/LaunchAgents/${LABEL}.plist`)}`,
    "\tstate = running",
    "\tpid = 4242",
    "\tenvironment = {",
    "\t\tHOME => /synthetic/home/for-review",
    "\t\tSYNTHETIC_CREDENTIAL_NAME => SYNTHETIC_CREDENTIAL_VALUE",
    "\t}",
    "\tlast exit code = 0",
    "}",
    "",
  ].join("\n"));
  const result = await run(process.execPath, [
    ...preloads("no-native-plist.mjs", "fake-launchctl.mjs"), INSTALLER, "install",
    "--home", home, "--vendor-dir", vendorDir, "--node-bin", process.execPath,
  ], { env: { ...process.env, FAKE_LAUNCHCTL_DIR: fake, NO_NATIVE_LOG: join(home, "native.log") } });
  assert.equal(result.exitCode, 0, result.stderr);
  assert.match(result.stdout, new RegExp(`loaded ${LABEL.replaceAll(".", "\\.")}: state=running pid=4242 last exit=0\\n`));
  for (const secret of ["SYNTHETIC_CREDENTIAL_NAME", "SYNTHETIC_CREDENTIAL_VALUE", "/synthetic/home/for-review", "environment"]) {
    assert.ok(!result.stdout.includes(secret), `stdout leaks ${secret}`);
    assert.ok(!result.stderr.includes(secret), `stderr leaks ${secret}`);
  }
  assert.deepEqual((await calls(fake)).map((line) => line.split(" ")[0]), ["print", "enable", "bootstrap", "print"]);
});

test("a bootstrap failure after publication restores the previous plist, runtime and legacy runtime and reloads the previous job (portable)", async () => {
  const s = await seedPreviousJob({ legacy: true });
  const result = await run(process.execPath, [
    ...preloads("no-native-plist.mjs", "fake-launchctl.mjs"), INSTALLER, "install",
    "--home", s.home, "--vendor-dir", s.vendorDir, "--node-bin", process.execPath,
  ], { env: { ...process.env, FAKE_LAUNCHCTL_DIR: s.fake, FAKE_BOOTSTRAP_ONLY_IF: "previous-job", NO_NATIVE_LOG: join(s.home, "native.log") } });
  assert.equal(result.exitCode, 1, result.stdout);
  assert.match(result.stderr, /Bootstrap failed[\s\S]*previous files restored/);
  await assertPreviousJobIntact(s);
  assert.equal(await readFile(join(s.fake, "loaded"), "utf8"), s.plistPath, "the previous job is loaded again");
  const actions = (await calls(s.fake)).map((line) => line.split(" ")[0]);
  assert.deepEqual(actions.slice(0, 4), ["print", "bootout", "print", "enable"]);
  assert.ok(actions.length >= 8 && actions.slice(4, -2).every(action => action === "bootstrap"));
  assert.deepEqual(actions.slice(-2), ["print", "bootstrap"]);
});

// macOS only: the real job-app route (build-job-app) with a synthetic account home; codesign is made to fail
// before any real signing identity is used, and launchd is faked.
const nativeReason = process.platform !== "darwin" ? "macOS clang/sips required for the job-app build"
  : spawnSync("/usr/bin/xcrun", ["--find", "clang"]).status !== 0 ? "Command Line Tools clang missing" : false;
for (const legacy of [false, true]) {
  test(`a signing failure leaves an existing ${legacy ? "legacy" : "current"} job untouched, with no launchctl call`, { skip: nativeReason, timeout: 120000 }, async () => {
    const s = await seedPreviousJob({ legacy });
    const result = await run(process.execPath, [
      ...preloads("fake-signing-account.mjs", "fake-launchctl.mjs"), INSTALLER, "install",
      "--home", s.home, "--vendor-dir", s.vendorDir, "--node-bin", process.execPath,
    ], { env: { ...process.env, FAKE_ACCOUNT_HOME: s.home, FAKE_LAUNCHCTL_DIR: s.fake } });
    assert.equal(result.exitCode, 1, result.stdout);
    assert.match(result.stderr, /SYNTHETIC signing failure/);
    await assertPreviousJobIntact(s);
    assert.deepEqual(await calls(s.fake), [], "no launchctl call before the app exists");
  });
}
