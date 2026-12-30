/**
 * Render Service — programmatic video/still rendering via @remotion/renderer.
 *
 * Wraps Remotion's renderMedia and renderStill with job tracking,
 * progress callbacks, and brand-aware defaults.
 */

import { bundle } from "@remotion/bundler";
import { renderMedia, renderStill, selectComposition } from "@remotion/renderer";
import path from "path";
import { loadBrandConfig } from "../brand/schema";
import { brandConfigToColors, getAnimationDefaults } from "../remotion/lib/brand-bridge";
import type { BrandColors } from "../remotion/lib/types";

// --- Types ---

export type RenderFormat = "mp4" | "webm" | "gif" | "png";

export type PlatformPreset = "youtube" | "linkedin" | "gif";

export type RenderJobStatus = "queued" | "bundling" | "rendering" | "done" | "failed";

export type RenderJob = {
  id: string;
  compositionId: string;
  status: RenderJobStatus;
  progress: number;
  outputPath?: string;
  imageBase64?: string;
  mimeType?: string;
  error?: string;
  startedAt: number;
  completedAt?: number;
};

export type RenderOptions = {
  /** Composition ID (must be registered in Root.tsx) */
  compositionId: string;
  /** Input props for the composition */
  inputProps?: Record<string, unknown>;
  /** Omit to receive the encoded media in the result. */
  outputPath?: string;
  /** Output format */
  format?: RenderFormat;
  /** Video codec (for mp4/webm) */
  codec?: "h264" | "vp8" | "vp9";
  /** Quality (0-100 for images, CRF for video — lower = better) */
  quality?: number;
  /** For GIF: render every Nth frame */
  everyNthFrame?: number;
  /** Progress callback */
  onProgress?: (progress: number) => void;
};

export type StillOptions = {
  compositionId: string;
  inputProps?: Record<string, unknown>;
  outputPath?: string;
  /** Frame number to capture */
  frame?: number;
  /** Image format */
  format?: "png" | "jpeg" | "webp";
};

// --- Paths ---

const REMOTION_ROOT = path.resolve(__dirname, "../../remotion");
const REMOTION_ENTRY = path.join(REMOTION_ROOT, "src/index.ts");

// --- Job Tracking ---

const jobs = new Map<string, RenderJob>();

function createJobId(): string {
  return `render-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
}

export function getJob(id: string): RenderJob | undefined {
  return jobs.get(id);
}

export function listJobs(): RenderJob[] {
  return Array.from(jobs.values()).sort((a, b) => b.startedAt - a.startedAt);
}

// --- Bundle Cache ---

let bundlePromise: Promise<string> | undefined;

function ensureBundle(): Promise<string> {
  if (bundlePromise) return bundlePromise;
  const pending = bundle({ entryPoint: REMOTION_ENTRY });
  bundlePromise = pending;
  pending.catch(() => {
    // A clear during bundling may have started another build.
    if (bundlePromise === pending) bundlePromise = undefined;
  });
  return pending;
}

/** Clear the cached bundle (forces rebuild on next render) */
export function clearBundleCache(): void {
  bundlePromise = undefined;
}

// --- Render Functions ---

async function runRender(
  opts: RenderOptions | StillOptions,
  mimeType: string,
  render: (
    serveUrl: string,
    composition: Awaited<ReturnType<typeof selectComposition>>,
    job: RenderJob,
  ) => Promise<Buffer | null>,
): Promise<RenderJob> {
  const job: RenderJob = {
    id: createJobId(),
    compositionId: opts.compositionId,
    status: "queued",
    progress: 0,
    startedAt: Date.now(),
  };
  jobs.set(job.id, job);

  let imageBase64: string | undefined;
  try {
    job.status = "bundling";
    const bundled = await ensureBundle();
    const composition = await selectComposition({
      serveUrl: bundled,
      id: opts.compositionId,
      inputProps: opts.inputProps ?? {},
    });

    job.status = "rendering";
    const buffer = await render(bundled, composition, job);
    if (!opts.outputPath) {
      if (!buffer?.length) throw new Error("Renderer returned no media. Retry with an output path.");
      imageBase64 = buffer.toString("base64");
    }
    job.status = "done";
    job.progress = 100;
    job.outputPath = opts.outputPath;
    job.mimeType = mimeType;
  } catch (err) {
    job.status = "failed";
    job.error = err instanceof Error ? err.message : String(err);
  }
  job.completedAt = Date.now();
  // Keep large inline payloads out of the job history.
  return imageBase64 ? { ...job, imageBase64 } : job;
}

/** Render a video/GIF from a composition. */
export async function renderVideo(opts: RenderOptions): Promise<RenderJob> {
  const mime = opts.format === "gif" ? "image/gif" : opts.format === "webm" ? "video/webm" : "video/mp4";
  return runRender(opts, mime, async (serveUrl, composition, job) => {
    const codec = opts.format === "gif" ? "gif"
      : opts.format === "webm" ? (opts.codec ?? "vp8")
      : (opts.codec ?? "h264");

    const result = await renderMedia({
      composition,
      serveUrl,
      codec,
      outputLocation: opts.outputPath,
      inputProps: opts.inputProps ?? {},
      everyNthFrame: opts.everyNthFrame ?? (opts.format === "gif" ? 2 : 1),
      onProgress: ({ progress }) => {
        job.progress = Math.round(progress * 100);
        opts.onProgress?.(job.progress);
      },
    });
    return result?.buffer ?? null;
  });
}

/** Render a single frame (thumbnail/still). */
export async function renderThumbnail(opts: StillOptions): Promise<RenderJob> {
  return runRender(opts, `image/${opts.format ?? "png"}`, async (serveUrl, composition) => {
    const result = await renderStill({
      composition,
      serveUrl,
      output: opts.outputPath,
      frame: opts.frame ?? 60,
      inputProps: opts.inputProps ?? {},
      imageFormat: opts.format ?? "png",
    });
    return result?.buffer ?? null;
  });
}

/**
 * Build brand-aware input props for a composition.
 * Loads brand.json from a project and converts to BrandColors.
 */
export async function buildBrandProps(
  projectPath: string,
): Promise<{ brand: BrandColors; animationDefaults: ReturnType<typeof getAnimationDefaults> } | null> {
  const { config, errors } = await loadBrandConfig(projectPath);
  if (errors.length > 0) {
    console.error("Brand config errors:", errors);
    return null;
  }

  return {
    brand: brandConfigToColors(config),
    animationDefaults: getAnimationDefaults(config),
  };
}
