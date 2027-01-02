/**
 * MLX LLM - Local MLX server via OpenAI-compatible HTTP API
 *
 * Uses mlx-lm.server at 127.0.0.1:8081 for Qwen2.5-Coder-14B or similar.
 * Tracks usage to cost-tracker with tier: "free".
 *
 * ENV: LLM_BACKEND=mlx to enable
 * ENV: MLX_URL to override endpoint (default: http://127.0.0.1:8081)
 */

import { join } from "path";
import { homedir } from "os";
import { logCost } from "./cost-tracker";

export function resolveMLXBaseURL(
  env: Record<string, string | undefined> = process.env,
): string {
  return env.MLX_URL || "http://127.0.0.1:8081";
}

const MLX_BASE_URL = resolveMLXBaseURL();
const MLX_CHAT_URL = `${MLX_BASE_URL}/v1/chat/completions`;
const MODEL = process.env.MLX_MODEL || "mlx-community/Qwen2.5-Coder-14B-Instruct-4bit";

// Persistent JSONL cost log — same path as cloud-llm
const COST_LOG_DIR =
  process.env.GOLEMS_STATE_DIR || join(homedir(), ".golems-zikaron");
const COST_LOG_PATH = join(COST_LOG_DIR, "api_costs.jsonl");

function trackUsage(
  source: string,
  inputTokens: number,
  outputTokens: number,
) {
  const timestamp = new Date().toISOString();
  try {
    logCost(COST_LOG_PATH, {
      timestamp,
      model: `mlx-${MODEL}`,
      source,
      input_tokens: inputTokens,
      output_tokens: outputTokens,
      cost_usd: 0,
      tier: "free",
    });
  } catch {
    // Don't let logging failures break the main flow
  }
}

/**
 * Run a prompt through MLX via OpenAI-compatible API.
 */
export async function runMLX(
  prompt: string,
  source = "unknown",
): Promise<string | null> {
  try {
    const resp = await fetch(MLX_CHAT_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: MODEL,
        messages: [{ role: "user", content: prompt }],
      }),
    });

    if (!resp.ok) {
      const errBody = await resp.text();
      console.error(
        `[MLX] API error ${resp.status} (source: ${source}):`,
        errBody,
      );
      return null;
    }

    const data = (await resp.json()) as {
      choices?: Array<{ message?: { content?: string } }>;
      usage?: { prompt_tokens?: number; completion_tokens?: number };
    };

    const text = data.choices?.[0]?.message?.content?.trim() ?? "";
    const inputTokens = data.usage?.prompt_tokens ?? 0;
    const outputTokens = data.usage?.completion_tokens ?? 0;

    trackUsage(source, inputTokens, outputTokens);
    return text;
  } catch (err) {
    console.error(`[MLX] Error (source: ${source}):`, err);
    return null;
  }
}

/**
 * Run a prompt through MLX and parse JSON from response.
 */
export async function runMLXJSON<T>(
  prompt: string,
  source = "unknown",
): Promise<T | null> {
  const result = await runMLX(prompt, source);

  if (!result) return null;

  try {
    const match = result.match(/\{[\s\S]*\}/);
    if (match) {
      return JSON.parse(match[0]) as T;
    }
  } catch (e) {
    console.error(`[MLX] JSON parse error (source: ${source}):`, e);
  }

  return null;
}
