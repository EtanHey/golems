import { expect, test } from "bun:test";
import { qwenConfigFromProfile } from "../vendor/narrationlayer/profiles.ts";
import { planBreathingPieces } from "../vendor/narrationlayer/src/pipelines/local-tts/breathing.ts";
import { computeContentHashKey } from "../vendor/narrationlayer/src/pipelines/local-tts/take-cache.ts";

test("vendored sentence profiles keep commas and colons inside sentences", () => {
  const config = qwenConfigFromProfile({ id: "synthetic", render: { splitting: "sentence" } });
  expect(config.splitting).toBe("sentence");
  const text = "First, we check the garden. Next: we water the flowers, gently. Finally, we rest!";
  const pieces = planBreathingPieces(text, 0.5, 0.2, 0.3, 0.2, config.splitting);
  expect(pieces.map(piece => piece.text)).toEqual([
    "First, we check the garden.", "Next: we water the flowers, gently.", "Finally, we rest!",
  ]);
  expect(planBreathingPieces(text, 0.5, 0.2, 0.3).length).toBeGreaterThan(pieces.length);
});

test("vendored sentence mode retains the long-sentence safety cap", () => {
  const text = Array.from({ length: 40 }, (_, i) => `word${i}${i === 19 ? ',' : ''}`).join(" ") + ".";
  const pieces = planBreathingPieces(text, 0.5, 0.2, 0.3, 0.2, "sentence");
  expect(pieces).toHaveLength(2);
  expect(pieces.map(piece => piece.text).join(" ")).toBe(text);
  for (const piece of pieces) expect(piece.text.split(/\s+/).length).toBeLessThanOrEqual(24);
});

test("sentence takes cannot reuse a default-mode frozen take", () => {
  const key = splitting => computeContentHashKey({ spokenText: "A synthetic garden.",
    referenceAudioSha256: "a".repeat(64), referenceText: "Synthetic.", params: { splitting } });
  expect(key("default")).toBe(key(undefined));
  expect(key("sentence")).not.toBe(key(undefined));
});
