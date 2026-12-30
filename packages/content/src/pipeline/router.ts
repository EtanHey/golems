/**
 * Pipeline router — AI-powered idea → pipeline selection.
 *
 * Takes a creative idea (text description) and uses LLM to select
 * the best pipeline(s) from the registry. Supports multi-pipeline
 * combinations for complex ideas.
 */

import { runLLMJSON } from "@golems/shared/lib/llm";
import { getRegistry, getRegistryForPrompt } from "./registry";
import type { OutputFormat } from "./registry";
import { z } from "zod";

const routingResultSchema = z.object({
  success: z.boolean(),
  steps: z.array(z.object({
    pipelineId: z.string(),
    reason: z.string(),
    input: z.string(),
    outputFormat: z.enum(["mp4", "gif", "png", "svg", "jpg", "webp", "pdf"]),
    params: z.record(z.string(), z.unknown()),
  })),
  reasoning: z.string(),
  confidence: z.number().min(0).max(1),
  isMultiPipeline: z.boolean(),
});

export interface RoutingRequest {
  /** The creative idea to route */
  idea: string;
  /** Preferred output format (optional — AI will choose if not specified) */
  preferredFormat?: OutputFormat;
  /** Project name for brand context */
  project?: string;
  /** Whether to allow multi-pipeline combinations */
  allowMulti?: boolean;
}

export interface PipelineStep {
  /** Pipeline ID from registry */
  pipelineId: string;
  /** Why this pipeline was chosen */
  reason: string;
  /** Input to this step (for multi-pipeline, use "$previous" for the last output) */
  input: string;
  /** Expected output format */
  outputFormat: OutputFormat;
  /** Pipeline-specific parameters */
  params: Record<string, unknown>;
}

export interface RoutingResult {
  /** Whether a suitable pipeline was found */
  success: boolean;
  /** Ordered list of pipeline steps to execute */
  steps: PipelineStep[];
  /** Overall reasoning for the routing decision */
  reasoning: string;
  /** Confidence score (0-1) */
  confidence: number;
  /** Whether this is a multi-pipeline combination */
  isMultiPipeline: boolean;
}

/** Build the system prompt for pipeline routing. */
function buildRoutingPrompt(registryJson: string): string {
  return `You are a content pipeline router. Given a creative idea, select the best pipeline(s) to produce the content.

Available pipelines:
${registryJson}

Rules:
1. Choose the pipeline that best matches the idea's intent and output needs.
2. For multi-pipeline combinations, order steps so each step's output feeds the next.
3. Set confidence based on how well the idea matches the pipeline's "bestFor" list.
4. Use "dataviz" only for BrainLayer statistics with params.type "brain". Decline unsupported data sources.
5. If the idea involves AI-generated imagery, prefer "comfyui".
6. If the idea involves animation, code demos, or video, prefer "remotion".
7. Use a single step for simple requests.
8. For a dependent remotion step, set input to "$previous" and place "$previous" as the entire value of the target property in params.inputProps. For example, a ProductHero title-card scene can use background: {"type":"image","value":"$previous"} after comfyui. Leave independent steps literal.

Respond with JSON only (no markdown, no explanation outside JSON):
{
  "success": true,
  "steps": [
    {
      "pipelineId": "pipeline-id",
      "reason": "why this pipeline",
      "input": "what goes into this step",
      "outputFormat": "png|mp4|gif|svg",
      "params": { "style": "social", "compositionId": "BrainGrowth", ... }
    }
  ],
  "reasoning": "overall explanation of the routing decision",
  "confidence": 0.85,
  "isMultiPipeline": false
}`;
}

/** Route a creative idea to the best pipeline(s). */
export async function routeIdea(
  request: RoutingRequest,
): Promise<RoutingResult> {
  const registry = getRegistry();
  const registryJson = getRegistryForPrompt();

  const systemPrompt = buildRoutingPrompt(registryJson);

  let userPrompt = `Route this creative idea to the best pipeline:\n\n"${request.idea}"`;

  if (request.preferredFormat) {
    userPrompt += `\n\nPreferred output format: ${request.preferredFormat}`;
  }
  if (request.project) {
    userPrompt += `\nProject: ${request.project} (apply brand styling)`;
  }
  if (request.allowMulti === false) {
    userPrompt += `\nConstraint: Use only a single pipeline (no combinations).`;
  }

  const fullPrompt = `${systemPrompt}\n\n${userPrompt}`;

  const result = await runLLMJSON(
    fullPrompt,
    routingResultSchema,
    "content-pipeline-router",
  );

  const idea = request.idea.toLowerCase();
  const dataRequest = /\b(?:brain(?:layer)?|jobs?|finance|activity)\b/.test(idea)
    && /\b(?:charts?|reports?|infographics?|graphs?|statistics|stats|counts?)\b/.test(idea);
  if (dataRequest) {
    const declined = unsupportedSource(request.idea);
    if (declined) return declined;
  }
  if (result && !result.success) return result;
  if (!result || !result.steps || result.steps.length === 0) {
    return fallbackRoute(request, dataRequest);
  }

  // Validate pipeline IDs exist in registry
  for (const step of result.steps) {
    const pipeline = registry.get(step.pipelineId);
    if (step.pipelineId === "dataviz") {
      const declined = unsupportedSource(request.idea, step.params.type);
      if (declined) return declined;
    }
    if (!pipeline) {
      return fallbackRoute(request, dataRequest);
    }
  }

  return {
    ...result,
    isMultiPipeline: result.steps.length > 1,
  };
}

function unsupportedSource(idea: string, type?: unknown): RoutingResult | undefined {
  const brain = /\bbrain(?:layer)?\b/i.test(idea);
  const subject = brain
    ? idea.replace(/\bfor (?:the |our )?(?:jobs?|finance) (?:team|department)\b/gi, "")
    : idea;
  const retired = /\b(jobs?|finance)\b/i.exec(subject)?.[0]
    ?? (brain ? undefined : /\bactivity\b/i.exec(idea)?.[0]);
  const source = type != null && type !== "brain" ? type : retired;
  if (source === undefined) return;
  return {
    success: false,
    steps: [],
    reasoning: `Unsupported data source: ${source}. Only brain is available.`,
    confidence: 0,
    isMultiPipeline: false,
  };
}

/** Keyword-based fallback when AI routing fails. */
function fallbackRoute(
  request: RoutingRequest,
  dataRequest: boolean,
): RoutingResult {
  const idea = request.idea.toLowerCase();

  // Keyword matching
  const videoKeywords = [
    "animate",
    "animation",
    "video",
    "demo",
    "showcase",
    "walkthrough",
    "motion",
  ];
  const imageKeywords = [
    "generate",
    "create image",
    "illustration",
    "meme",
    "merch",
    "design",
    "background",
  ];

  let pipelineId = "dataviz";
  let outputFormat: OutputFormat = "png";

  if (videoKeywords.some((kw) => idea.includes(kw))) {
    pipelineId = "remotion";
    outputFormat = "mp4";
  } else if (!dataRequest && (imageKeywords.some((kw) => idea.includes(kw)) || /\bart\b/.test(idea))) {
    pipelineId = "comfyui";
    outputFormat = "png";
  }

  if (pipelineId === "dataviz") {
    const declined = unsupportedSource(request.idea);
    if (declined) return declined;
  }

  if (request.preferredFormat) {
    outputFormat = request.preferredFormat;
  }

  return {
    success: true,
    steps: [
      {
        pipelineId,
        reason: "Fallback keyword-based routing (AI routing unavailable)",
        input: request.idea,
        outputFormat,
        params: pipelineId === "dataviz" ? { type: "brain" } : {},
      },
    ],
    reasoning: `Keyword match selected ${pipelineId} pipeline.`,
    confidence: 0.5,
    isMultiPipeline: false,
  };
}
