/**
 * Pipeline executor — runs pipeline steps from routing results.
 *
 * Supports single-pipeline and multi-pipeline execution.
 * Each step produces output that can feed into the next step.
 */

import { getRegistry } from "./registry";
import type { PipelineStep, RoutingResult } from "./router";

export interface ExecutionResult {
  /** Whether execution completed successfully */
  success: boolean;
  /** Output file paths (one per step) */
  outputs: StepOutput[];
  /** Total execution time in ms */
  totalDurationMs: number;
  /** Error message if failed */
  error?: string;
}

export interface StepOutput {
  pipelineId: string;
  outputPath?: string;
  outputBase64?: string;
  mimeType: string;
  durationMs: number;
  qualityScore?: number;
  metadata?: Record<string, unknown>;
}

export interface ExecutionContext {
  /** Project name for brand styling */
  project?: string;
  /** Output directory override */
  outputDir?: string;
  /** Render service URL (default: http://localhost:3001) */
  serviceUrl?: string;
}

const DEFAULT_SERVICE_URL = "http://localhost:3001";

/** Execute a routing result — runs all pipeline steps in sequence. */
export async function executePlan(
  plan: RoutingResult,
  context: ExecutionContext = {},
): Promise<ExecutionResult> {
  const startTime = Date.now();
  const outputs: StepOutput[] = [];
  const serviceUrl = context.serviceUrl ?? DEFAULT_SERVICE_URL;

  if (!plan.success || plan.steps.length === 0) {
    return {
      success: false,
      outputs: [],
      totalDurationMs: 0,
      error: "No valid pipeline steps in plan",
    };
  }

  for (const step of plan.steps) {
    try {
      const stepStart = Date.now();
      const output = await executeStep(step, serviceUrl, context, outputs);
      if (!output.outputPath?.trim() && !output.outputBase64?.trim()) {
        return {
          success: false, outputs, totalDurationMs: Date.now() - startTime,
          error: `${step.pipelineId} returned no file or data`,
        };
      }
      output.durationMs = Date.now() - stepStart;
      outputs.push(output);
    } catch (err) {
      const error = `Step ${step.pipelineId} failed: ${(err as Error).message}`;
      return {
        success: false,
        outputs,
        totalDurationMs: Date.now() - startTime,
        error,
      };
    }
  }

  return {
    success: true,
    outputs,
    totalDurationMs: Date.now() - startTime,
  };
}

/** Execute a single pipeline step via render service. */
async function executeStep(
  step: PipelineStep,
  serviceUrl: string,
  context: ExecutionContext,
  previousOutputs: StepOutput[],
): Promise<StepOutput> {
  const registry = getRegistry();
  const pipeline = registry.get(step.pipelineId);

  if (!pipeline) {
    throw new Error(`Pipeline not found: ${step.pipelineId}`);
  }

  if (!pipeline.endpoint) {
    throw new Error(`Pipeline ${step.pipelineId} has no endpoint`);
  }

  // Build request body based on pipeline type
  const body = buildRequestBody(step, context, previousOutputs);

  const response = await fetch(`${serviceUrl}${pipeline.endpoint}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

  if (!response.ok) {
    const error = await response.json().catch(() => ({ error: "Unknown error" }));
    throw new Error(
      `${step.pipelineId} returned ${response.status}: ${(error as Record<string, string>).error ?? "Unknown"}`,
    );
  }

  const result = (await response.json()) as Record<string, unknown>;
  if (result.status === "failed") {
    throw new Error(String(result.error ?? "Render failed"));
  }
  if (step.pipelineId === "remotion" && result.status !== "done") {
    throw new Error(String(result.error ?? "Render did not complete"));
  }

  return {
    pipelineId: step.pipelineId,
    outputPath: (result.outputPath ?? result.imagePath) as string | undefined,
    outputBase64: result.imageBase64 as string | undefined,
    mimeType: typeof result.mimeType === "string" ? result.mimeType : getMimeType(step.outputFormat),
    durationMs: 0, // Set by caller
    qualityScore: result.qualityPassed ? 1 : undefined,
    metadata: {
      ...result,
      imageBase64: undefined, // Don't duplicate large data
    },
  };
}

/** Replace exact references in composition props, including nested scene arrays. */
function renderProps(step: PipelineStep, previous?: StepOutput) {
  let referenced = false;
  function resolve(value: unknown): unknown {
    if (value === "$previous") {
      referenced = true;
      if (previous?.outputBase64) return `data:${previous.mimeType};base64,${previous.outputBase64}`;
      if (previous?.outputPath) return previous.outputPath;
      throw new Error("Missing previous output");
    }
    if (Array.isArray(value)) return value.map(resolve);
    if (value && typeof value === "object") {
      return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, resolve(item)]));
    }
    return value;
  }

  const props = resolve(step.params.inputProps ?? {}) as Record<string, unknown>;
  if (step.input === "$previous" && !referenced) {
    if (!previous) throw new Error("Missing previous output");
    throw new Error("Place $previous in params.inputProps at the scene property that consumes it");
  }
  return props;
}

/** Build the HTTP request body for a pipeline step. */
function buildRequestBody(
  step: PipelineStep,
  context: ExecutionContext,
  previousOutputs: StepOutput[],
): Record<string, unknown> {
  const params = { ...step.params };
  if (step.input === "$previous" && step.pipelineId !== "remotion") {
    throw new Error(`Unsupported previous output for ${step.pipelineId}`);
  }

  switch (step.pipelineId) {
    case "comfyui":
      return {
        prompt: step.input,
        style: params.style ?? "social",
        quality: params.quality ?? "social",
        quick: params.quick ?? false,
        maxRetries: params.maxRetries ?? 3,
      };

    case "remotion":
      if (!["mp4", "gif", "png"].includes(step.outputFormat)) {
        throw new Error("Choose mp4, gif or png for Remotion");
      }
      return {
        compositionId: params.compositionId ?? "CodeShowcase",
        inputProps: renderProps(step, previousOutputs.at(-1)),
        format: step.outputFormat,
        outputPath: context.outputDir
          ? `${context.outputDir}/remotion-${crypto.randomUUID()}.${step.outputFormat}`
          : undefined,
      };

    case "dataviz":
      return {
        type: params.type,
        format: params.format ?? "linkedin",
        project: context.project,
      };

    default:
      return {
        input: step.input,
        ...params,
      };
  }
}

function getMimeType(format: string): string {
  const mimeTypes: Record<string, string> = {
    mp4: "video/mp4",
    gif: "image/gif",
    png: "image/png",
    svg: "image/svg+xml",
    jpg: "image/jpeg",
    webp: "image/webp",
    pdf: "application/pdf",
  };
  return mimeTypes[format] ?? "application/octet-stream";
}
