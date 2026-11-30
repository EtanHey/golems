import { expect, test } from "bun:test";
import { mkdtempSync, readFileSync, mkdirSync, writeFileSync, rmSync, existsSync, cpSync } from "node:fs";
import { spawnSync } from "node:child_process";
import os from "node:os";
import path from "node:path";
import { createHash } from "node:crypto";
import { computeContentHashKey } from "../vendor/narrationlayer/local-tts-runner.ts";
import { prepareSpeechChannels } from "../src/spoken-form.mjs";
import { classifyVendorDrift, observeVendorState } from "../src/narration-vendor-drift.mjs";

test("drift CLI detects an edited text bridge in a temporary skill copy", () => {
  const root = mkdtempSync(path.join(os.tmpdir(), "revendor-bridge-"));
  try {
    const skill = path.join(root, "skill");
    for (const directory of ["vendor", "src", "scripts"]) {
      cpSync(new URL(`../${directory}`, import.meta.url), path.join(skill, directory), { recursive: true });
    }
    const bridge = "vendor/narrationlayer/text/transcription-equivalence.ts";
    const env = { ...process.env, SPOKENLAYER_UPSTREAM: "", NARRATIONLAYER_UPSTREAM: "" };
    const lint = () => {
      const result = spawnSync(process.execPath, [path.join(skill, "scripts/lint-narration-vendor-drift.mjs")],
        { encoding: "utf8", env, timeout: 10000 });
      expect(result.error).toBeUndefined();
      return { status: result.status, records: result.stdout.trim().split("\n").map(line => JSON.parse(line)) };
    };
    const before = lint();
    expect(before.records.some(row => row.target === bridge)).toBe(false);
    writeFileSync(path.join(skill, bridge), 'export * from "../src/quality/check-take.js";\n');
    const after = lint();
    expect(after.status).toBe(1);
    expect(after.records).toContainEqual(expect.objectContaining({
      target: bridge, metric: "VENDOR_AHEAD", verdict: "REJECTED",
    }));
    expect(after.records.at(-1).value).toBe(before.records.at(-1).value + 1);
  } finally { rmSync(root, { recursive: true, force: true }); }
});

test("profile identity, version and model independently invalidate frozen takes", () => {
  const input = { spokenText: "hello", referenceAudioSha256: "a".repeat(64), referenceText: "hello", params: {} };
  const original = computeContentHashKey(input);
  const keys = ["profileId", "profileVersion", "model"].map(field => computeContentHashKey({ ...input, [field]: "changed" }));
  expect(new Set([original, ...keys]).size).toBe(4);
});

test("the callback applies spoken forms once, before overlay replacements", () => {
  expect(prepareSpeechChannels("alpha", [{ term: "alpha", spoken: "5%" }])).toEqual({
    displayText: "alpha", synthInput: "5%",
  });
});

test("reference audio content is required and independently invalidates frozen takes", () => {
  const input = { spokenText: "hello", referenceAudioSha256: "a".repeat(64), referenceText: "hello", params: {} };
  expect(computeContentHashKey(input)).not.toBe(computeContentHashKey({ ...input, referenceAudioSha256: "b".repeat(64) }));
  expect(() => computeContentHashKey({ ...input, referenceAudioSha256: undefined, referenceClip: "clip.wav" })).toThrow("referenceAudioSha256");
});

test("pronunciation hints are refused before any synthesis or BUILD artifacts", () => {
  for (const hinted of ["Use shadcn{say:shad C N}.", "Use shadcn{Say:shad}.", "Use shadcn{ say:shad}.", "Use shadcn{say}."]) {
    expect(() => prepareSpeechChannels(hinted)).toThrow("PRONUNCIATION_HINT_UNSUPPORTED");
  }
  expect(() => prepareSpeechChannels("A plain {saying} in braces.")).not.toThrow();
  const base = path.resolve(import.meta.dir, '../../../../docs.local');
  mkdirSync(base, { recursive: true });
  const root = mkdtempSync(path.join(base, 'hint-refusal-'));
  try {
    const spec = path.join(root, 'spec.json');
    writeFileSync(spec, JSON.stringify({ id: 'hints', type: 'cinema', scenes: [
      { id: 'plain', script: 'This valid scene must not render first.', reference: 'missing-profile' },
      { id: 'hint', script: 'Use shadcn{say:shad C N}.', audioWav: 'missing.wav' },
    ] }));
    for (const script of ['synth-segments.mjs', 'build-dashboard.mjs']) {
      const result = spawnSync(process.execPath, [new URL(`../scripts/${script}`, import.meta.url).pathname,
        '--spec', spec, '--job-dir', path.join(root, 'job')], { encoding: 'utf8' });
      expect(result.status).toBe(1);
      expect(result.stderr).toContain('PRONUNCIATION_HINT_UNSUPPORTED');
      expect(existsSync(path.join(root, 'job'))).toBe(false);
    }
  } finally { rmSync(root, { recursive: true, force: true }); }
});

test("the real wrapper selects an accepted alias and frozen take with profile identity and install overlay", () => {
  const root = mkdtempSync(path.join(os.tmpdir(), "revendor-cache-"));
  try {
    const clip = path.join(root, "reference.wav");
    const token = path.join(root, "fixture-token");
    const overlay = path.join(root, "pronunciation.yaml");
    const output = path.join(root, "take.wav");
    const cache = path.join(root, "cache");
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
    const text = "P R by 21:00 alpha";
    const spokenText = "pull request by nine p m 5%";
    const referenceAudioSha256 = createHash("sha256").update(readFileSync(clip)).digest("hex");
    const cacheKey = computeContentHashKey({ spokenText, referenceAudioSha256, referenceText: "reference",
      profileId: "fixture-v2", profileVersion: "v2", model: "fixture-model", params: {} });
    mkdirSync(cache);
    writeFileSync(path.join(cache, `${cacheKey}.wav`), "synthetic frozen take; nonempty fixture");
    const env = { ...process.env, NARRATIONLAYER_ROOT: root, NARRATIONLAYER_PROFILES_FILE: "",
      NARRATIONLAYER_PRONUNCIATION_FILE: overlay };
    const wrapper = new URL("../scripts/local-tts.mjs", import.meta.url).pathname;
    const result = spawnSync(process.execPath, [wrapper, "--text", text, "--output", output,
      "--reference", "fixture", "--cache-dir", cache], { encoding: "utf8", env, timeout: 10000 });
    expect(result.status).toBe(0);
    expect(result.stderr).toContain(`cache HIT key=${cacheKey}`);
    expect(readFileSync(`${output}.spoken.txt`, "utf8")).toBe(spokenText);
    expect(JSON.parse(readFileSync(`${output}.cache.json`, "utf8"))).toEqual({ version: 1, cacheKey, cacheEnabled: true });
    expect(readFileSync(output, "utf8")).toBe("synthetic frozen take; nonempty fixture");
    // The path stays fixed: the real wrapper must miss after its reference bytes change.
    writeFileSync(clip, "replacement reference content at the same path");
    const replaced = spawnSync(process.execPath, [wrapper, "--text", text, "--output", output,
      "--reference", "fixture", "--cache-dir", cache], { encoding: "utf8", env, timeout: 10000 });
    expect(replaced.status).not.toBe(0); // Unreachable fixture daemon; no matching frozen take.
    expect(replaced.stderr).not.toContain(`cache HIT key=${cacheKey}`);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("every pending vendor rejection maps to a named open debt", async () => {
  const skillRoot = new URL("../", import.meta.url).pathname;
  const stamp = JSON.parse(readFileSync(new URL("../vendor/narrationlayer/VENDOR-VERSION", import.meta.url), "utf8"));
  const observed = await observeVendorState({ skillRoot, stamp });
  const result = classifyVendorDrift(stamp, observed, { upstreamAvailable: false });
  const debts = [...stamp.vendorSideFirst, ...stamp.upstreamSideFirst].filter(debt => debt.status === "open");
  for (const row of result.records.filter(row => row.verdict === "REJECTED")) {
    expect(debts.some(debt => debt.pairId === row.pairId && row.evidence.includes(debt.id))).toBe(true);
  }
});
