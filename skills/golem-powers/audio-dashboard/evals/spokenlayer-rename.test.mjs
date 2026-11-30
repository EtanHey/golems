// NarrationLayer is now SpokenLayer. The skill reads every SPOKENLAYER_* name first and falls back to the old
// NARRATIONLAYER_* name; its default data folder follows the engine (~/.spokenlayer, or ~/.narrationlayer while
// only that exists). The old-name callers elsewhere in evals/ stay as they were and must keep passing.
import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";

import { computeContentHashKey } from "../vendor/narrationlayer/local-tts-runner.ts";
import { loadPronunciationRules } from "../vendor/narrationlayer/pronunciation-config.ts";
import {
  isExpectedUpstreamCheckout,
  stampRepositoryName,
  upstreamRepositoryIdentity,
} from "../src/narration-vendor-drift.mjs";

const skillRoot = path.resolve(import.meta.dir, "..");
const stampPath = path.join(skillRoot, "vendor/narrationlayer/VENDOR-VERSION");

/** The ambient environment with every SpokenLayer/NarrationLayer name removed, plus `extra`. */
function cleanEnv(extra = {}) {
  const env = { ...process.env };
  for (const key of Object.keys(env)) {
    if (key.startsWith("SPOKENLAYER_") || key.startsWith("NARRATIONLAYER_")) delete env[key];
  }
  return { ...env, ...extra };
}

function tempRoot(label) {
  return mkdtempSync(path.join(os.tmpdir(), `spokenlayer-${label}-`));
}

function bootstrap(env) {
  const result = spawnSync(process.execPath, [path.join(skillRoot, "scripts/bootstrap.mjs"), "--json",
    "--daemon-url", "http://127.0.0.1:1"], { encoding: "utf8", env, timeout: 20000 });
  expect(result.error).toBeUndefined();
  return Object.fromEntries(JSON.parse(result.stdout).checks.map((check) => [check.name, check]));
}

test("bootstrap reads SPOKENLAYER_* profile and whisper names, and still reads the old names", () => {
  const root = tempRoot("bootstrap");
  try {
    const model = path.join(root, "ggml-fixture.bin");
    writeFileSync(model, "fixture model");
    const profiles = path.join(root, "profiles.local.yaml");
    const fresh = bootstrap(cleanEnv({ SPOKENLAYER_PROFILES_FILE: profiles, SPOKENLAYER_WHISPER_MODEL: model }));
    expect(fresh["tts-voice-profiles"]).toMatchObject({ ok: true, detail: `SPOKENLAYER_PROFILES_FILE=${profiles}` });
    expect(fresh["whisper-model"].detail).toBe(model);

    const legacy = bootstrap(cleanEnv({ NARRATIONLAYER_PROFILES_FILE: profiles, NARRATIONLAYER_WHISPER_MODEL: model }));
    expect(legacy["tts-voice-profiles"]).toMatchObject({ ok: true, detail: `NARRATIONLAYER_PROFILES_FILE=${profiles}` });
    expect(legacy["whisper-model"].detail).toBe(model);

    const rootOnly = bootstrap(cleanEnv({ SPOKENLAYER_ROOT: root }));
    expect(rootOnly["tts-voice-profiles"]).toMatchObject({ ok: true, detail: `SPOKENLAYER_ROOT=${root}` });
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("the pronunciation overlay reads SPOKENLAYER_PRONUNCIATION_FILE first, then the old name", () => {
  const root = tempRoot("pronunciation");
  try {
    const fresh = path.join(root, "fresh.yaml");
    const legacy = path.join(root, "legacy.yaml");
    writeFileSync(fresh, 'acronyms:\n  zeta: "fresh name"\n');
    writeFileSync(legacy, 'acronyms:\n  zeta: "legacy name"\n');
    const spoken = (env) => loadPronunciationRules({ env }).find((rule) => rule.term === "zeta")?.spoken;
    expect(spoken({ SPOKENLAYER_PRONUNCIATION_FILE: fresh })).toBe("fresh name");
    expect(spoken({ NARRATIONLAYER_PRONUNCIATION_FILE: legacy })).toBe("legacy name");
    expect(spoken({ SPOKENLAYER_PRONUNCIATION_FILE: fresh, NARRATIONLAYER_PRONUNCIATION_FILE: legacy })).toBe("fresh name");
    expect(() => loadPronunciationRules({ env: { SPOKENLAYER_PRONUNCIATION_FILE: ` ${path.delimiter} ` } }))
      .toThrow("must contain at least one path");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

/** A voice-profile fixture whose take is already frozen, so the real wrapper answers from the cache. */
function frozenTakeFixture(root) {
  const clip = path.join(root, "reference.wav");
  const token = path.join(root, "fixture-token");
  const overlay = path.join(root, "pronunciation.yaml");
  writeFileSync(clip, "synthetic reference; no live TTS");
  writeFileSync(token, "synthetic-token");
  writeFileSync(overlay, 'acronyms:\n  alpha: "5%"\n');
  writeFileSync(path.join(root, "profiles.local.yaml"), `profiles:
  - id: fixture-v2
    speaker: fixture
    profile_version: v2
    accepted: true
    renderer: voicelayer-qwen3
    render:
      model: fixture-model
      reference_clip: ${clip}
      reference_text: reference
      auth_token_file: ${token}
      daemon_url: http://127.0.0.1:1
`);
  const spokenText = "pull request by nine p m 5%";
  const referenceAudioSha256 = createHash("sha256").update(readFileSync(clip)).digest("hex");
  const cacheKey = computeContentHashKey({ spokenText, referenceAudioSha256, referenceText: "reference",
    profileId: "fixture-v2", profileVersion: "v2", model: "fixture-model", params: {} });
  return { overlay, cacheKey, spokenText, text: "P R by 21:00 alpha" };
}

function runWrapper(fixture, root, env, extraArgs = []) {
  const output = path.join(root, `take-${Math.random().toString(16).slice(2)}.wav`);
  const result = spawnSync(process.execPath, [path.join(skillRoot, "scripts/local-tts.mjs"), "--text", fixture.text,
    "--output", output, "--reference", "fixture", ...extraArgs], { encoding: "utf8", env, timeout: 10000 });
  return { result, output };
}

test("the real wrapper finds profiles and overlays under the SPOKENLAYER_* names alone", () => {
  const root = tempRoot("wrapper");
  try {
    const fixture = frozenTakeFixture(root);
    const cache = path.join(root, "cache");
    mkdirSync(cache);
    writeFileSync(path.join(cache, `${fixture.cacheKey}.wav`), "frozen take");
    const env = cleanEnv({ SPOKENLAYER_ROOT: root, SPOKENLAYER_PROFILES_FILE: "",
      SPOKENLAYER_PRONUNCIATION_FILE: fixture.overlay });
    const { result, output } = runWrapper(fixture, root, env, ["--cache-dir", cache]);
    expect(result.status).toBe(0);
    expect(result.stderr).toContain(`cache HIT key=${fixture.cacheKey}`);
    expect(readFileSync(`${output}.spoken.txt`, "utf8")).toBe(fixture.spokenText);
    expect(result.stderr).not.toContain("deprecated name");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("the runner's default take cache is ~/.spokenlayer, or ~/.narrationlayer while only that exists", () => {
  const root = tempRoot("default-cache");
  try {
    const fixture = frozenTakeFixture(root);
    const env = (home) => cleanEnv({ HOME: home, NARRATIONLAYER_ROOT: root, NARRATIONLAYER_PROFILES_FILE: "",
      NARRATIONLAYER_PRONUNCIATION_FILE: fixture.overlay });
    for (const folder of [".narrationlayer", ".spokenlayer"]) {
      const home = path.join(root, `home${folder}`);
      mkdirSync(path.join(home, folder, "tts-cache"), { recursive: true });
      writeFileSync(path.join(home, folder, "tts-cache", `${fixture.cacheKey}.wav`), `frozen in ${folder}`);
      const { result, output } = runWrapper(fixture, root, env(home));
      expect(result.stderr).toContain(`cache HIT key=${fixture.cacheKey}`);
      expect(result.status).toBe(0);
      expect(readFileSync(output, "utf8")).toBe(`frozen in ${folder}`);
    }
    // Both folders present: the new one wins, the old one is never touched.
    const both = path.join(root, "home-both");
    for (const folder of [".narrationlayer", ".spokenlayer"]) {
      mkdirSync(path.join(both, folder, "tts-cache"), { recursive: true });
      writeFileSync(path.join(both, folder, "tts-cache", `${fixture.cacheKey}.wav`), `frozen in ${folder}`);
    }
    const { output } = runWrapper(fixture, root, env(both));
    expect(readFileSync(output, "utf8")).toBe("frozen in .spokenlayer");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("rejected-take purge uses the same default cache folder as the runner", () => {
  const root = tempRoot("purge");
  try {
    const home = path.join(root, "home");
    const cacheDir = path.join(home, ".spokenlayer", "tts-cache");
    mkdirSync(cacheDir, { recursive: true });
    mkdirSync(path.join(home, ".narrationlayer", "tts-cache"), { recursive: true });
    const cacheKey = "c".repeat(64);
    writeFileSync(path.join(cacheDir, `${cacheKey}.wav`), "rejected take");
    const wav = path.join(root, "segment.wav");
    writeFileSync(`${wav}.cache.json`, JSON.stringify({ version: 1, cacheKey, cacheEnabled: true }));
    const code = `const { purgeRejectedTakeCaches } = await import(${JSON.stringify(path.join(skillRoot, "src/take-cache.mjs"))});
      console.log(JSON.stringify(purgeRejectedTakeCaches({ artifacts: [{ id: "s1", wav: ${JSON.stringify(wav)} }], rejectedSegments: ["s1"] })));`;
    const result = spawnSync(process.execPath, ["-e", code], { encoding: "utf8", env: cleanEnv({ HOME: home }) });
    expect(result.status).toBe(0);
    expect(JSON.parse(result.stdout)[0]).toMatchObject({ segment: "s1", status: "PURGED" });
    expect(existsSync(path.join(cacheDir, `${cacheKey}.wav`))).toBe(false);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("a checkout cloned under the renamed GitHub name is the same upstream; another repository is not", () => {
  const legacy = "EtanHey/narrationlayer";
  for (const origin of ["https://github.com/EtanHey/spokenlayer.git", "git@github.com:etanhey/SpokenLayer.git",
    "https://github.com/EtanHey/narrationlayer"]) {
    expect(upstreamRepositoryIdentity(origin)).toBe(upstreamRepositoryIdentity(legacy));
  }
  expect(upstreamRepositoryIdentity("EtanHey/not-narrationlayer")).not.toBe(upstreamRepositoryIdentity(legacy));
  expect(upstreamRepositoryIdentity("EtanHey/spokenlayer-fork")).not.toBe(upstreamRepositoryIdentity(legacy));
  // The stamp keeps its spelling until it reads a checkout under the new name.
  expect(stampRepositoryName(legacy, "etanhey/narrationlayer")).toBe(legacy);
  expect(stampRepositoryName(legacy, "etanhey/spokenlayer")).toBe("EtanHey/spokenlayer");
  expect(stampRepositoryName("EtanHey/spokenlayer", "etanhey/spokenlayer")).toBe("EtanHey/spokenlayer");
  expect(stampRepositoryName(legacy, "etanhey/other")).toBe(legacy);
});

function gitCheckout(origin) {
  const root = tempRoot("checkout");
  for (const args of [["init", "-q"], ["remote", "add", "origin", origin],
    ["-c", "user.name=fixture", "-c", "user.email=fixture@example.com", "commit", "-q", "--allow-empty", "-m", "fixture"]]) {
    expect(spawnSync("git", args, { cwd: root }).status).toBe(0);
  }
  return root;
}

test("the drift lint accepts a SpokenLayer-named checkout and reads SPOKENLAYER_UPSTREAM first", async () => {
  const stamp = JSON.parse(readFileSync(stampPath, "utf8"));
  const renamed = gitCheckout("https://github.com/EtanHey/spokenlayer.git");
  const other = gitCheckout("https://github.com/EtanHey/other.git");
  try {
    expect(await isExpectedUpstreamCheckout(renamed, stamp)).toBe(true);
    expect(await isExpectedUpstreamCheckout(other, stamp)).toBe(false);
    const lint = (env) => {
      const result = spawnSync(process.execPath, [path.join(skillRoot, "scripts/lint-narration-vendor-drift.mjs")],
        { cwd: skillRoot, encoding: "utf8", env, timeout: 20000 });
      return result.stdout.trim().split("\n").map((line) => JSON.parse(line));
    };
    // A real checkout (here with no files) is compared in full, so no UPSTREAM_UNAVAILABLE record appears.
    for (const env of [cleanEnv({ SPOKENLAYER_UPSTREAM: renamed }), cleanEnv({ NARRATIONLAYER_UPSTREAM: renamed })]) {
      const records = lint(env);
      expect(records.some((row) => row.metric === "UPSTREAM_UNAVAILABLE")).toBe(false);
      expect(records.some((row) => row.metric === "VENDOR_BEHIND" && row.value === "missing")).toBe(true);
    }
    // The new name wins: an empty SPOKENLAYER_UPSTREAM switches the old one off.
    const records = lint(cleanEnv({ SPOKENLAYER_UPSTREAM: "", NARRATIONLAYER_UPSTREAM: renamed }));
    expect(records).toContainEqual(expect.objectContaining({ metric: "UPSTREAM_UNAVAILABLE", value: "stamp-only",
      sourcePath: "<env:SPOKENLAYER_UPSTREAM>" }));
  } finally {
    rmSync(renamed, { recursive: true, force: true });
    rmSync(other, { recursive: true, force: true });
  }
});

test("the skill's visible name is Spoken Dashboard; its id and vendor path are unchanged", () => {
  const skill = readFileSync(path.join(skillRoot, "SKILL.md"), "utf8");
  expect(skill).toMatch(/^name: audio-dashboard$/m);
  expect(skill).toMatch(/^# Spoken Dashboard$/m);
  expect(skill).toContain("formerly NarrationLayer");
  expect(readFileSync(path.join(skillRoot, "scripts/build-dashboard.mjs"), "utf8")).toContain('"Spoken Dashboard"');
  expect(JSON.parse(readFileSync(stampPath, "utf8"))).toMatchObject({ vendor: "narrationlayer",
    upstream: { repository: "EtanHey/narrationlayer" } });
});
