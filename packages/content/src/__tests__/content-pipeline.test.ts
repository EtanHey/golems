import { executePlan } from "../pipeline/executor";
import type { RoutingResult } from "../pipeline/router";
import { spyOn, describe, it, expect, beforeEach, afterEach } from "bun:test";
import { existsSync, rmSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "fs";
import { join } from "path";
import { tmpdir } from "os";

// Each setup owns a fresh directory, including across concurrent test processes.
let TEST_BASE: string;
let TEST_TASKS_DIR: string;
let TEST_DRAFTS_DIR: string;
let TEST_RESEARCH_DIR: string;

// Helper to create test directories
function setupTestDirs() {
  TEST_BASE = mkdtempSync(join(tmpdir(), "content-pipeline-test-"));
  TEST_TASKS_DIR = join(TEST_BASE, "tasks");
  TEST_DRAFTS_DIR = join(TEST_BASE, "drafts");
  TEST_RESEARCH_DIR = join(TEST_BASE, "research/gits");
  mkdirSync(TEST_TASKS_DIR, { recursive: true });
  mkdirSync(TEST_DRAFTS_DIR, { recursive: true });
  mkdirSync(TEST_RESEARCH_DIR, { recursive: true });
  return TEST_BASE;
}

function cleanupTestDirs(base = TEST_BASE) {
  if (existsSync(base)) {
    rmSync(base, { recursive: true, force: true });
  }
}

describe("Content Pipeline - Fixture Isolation", () => {
  it("should preserve overlapping fixtures when another owner sets up and cleans up", async () => {
    const bases: string[] = [];
    try {
      const [first, second] = await Promise.all(
        ["first", "second"].map(async (owner) => {
          const base = setupTestDirs();
          bases.push(base);
          const marker = join(base, `${owner}.json`);
          writeFileSync(marker, owner);
          // Both setups finish before either owner reads its fixture.
          await Promise.resolve();
          expect(readFileSync(marker, "utf-8")).toBe(owner);
          return { base, marker };
        }),
      );

      expect(first.base).not.toBe(second.base);
      cleanupTestDirs(first.base);
      expect(existsSync(first.base)).toBe(false);
      expect(readFileSync(second.marker, "utf-8")).toBe("second");
    } finally {
      for (const base of bases) cleanupTestDirs(base);
    }
  });
});

// Synthetic content task
interface ContentTask {
  id: string;
  topic: string;
  repo: string;
  status: "created" | "researching" | "drafting" | "verifying" | "review" | "posted" | "failed";
  createdAt: string;
  updatedAt: string;
  researchPath?: string;
  draftPath?: string;
  verificationAttempts: number;
  lastVerification?: {
    confidence: number;
    corrections: string[];
  };
  error?: string;
}

// Local content task helpers for testing
function createContentTask(topic: string, repo: string = "test-repo"): ContentTask {
  const id = `task-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  const task: ContentTask = {
    id,
    topic,
    repo,
    status: "created",
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
    verificationAttempts: 0,
  };
  writeFileSync(join(TEST_TASKS_DIR, `${id}.json`), JSON.stringify(task, null, 2));
  return task;
}

function loadContentTask(taskId: string): ContentTask | null {
  const path = join(TEST_TASKS_DIR, `${taskId}.json`);
  if (!existsSync(path)) return null;
  try {
    return JSON.parse(readFileSync(path, "utf-8"));
  } catch {
    return null;
  }
}

function saveContentTask(task: ContentTask): void {
  task.updatedAt = new Date().toISOString();
  writeFileSync(join(TEST_TASKS_DIR, `${task.id}.json`), JSON.stringify(task, null, 2));
}

describe("Content Pipeline - Task Creation", () => {
  beforeEach(setupTestDirs);
  afterEach(cleanupTestDirs);

  it("should create task with correct structure", () => {
    const task = createContentTask("test topic", "test-repo");

    expect(task.id).toMatch(/^task-\d+-[a-z0-9]+$/);
    expect(task.topic).toBe("test topic");
    expect(task.repo).toBe("test-repo");
    expect(task.status).toBe("created");
    expect(task.verificationAttempts).toBe(0);
    expect(task.createdAt).toBeDefined();
  });

  it("should save task to disk", () => {
    const task = createContentTask("disk test", "test-repo");
    const path = join(TEST_TASKS_DIR, `${task.id}.json`);

    expect(existsSync(path)).toBe(true);

    const loaded = JSON.parse(readFileSync(path, "utf-8"));
    expect(loaded.topic).toBe("disk test");
  });

  it("should load task from disk", () => {
    const task = createContentTask("load test", "test-repo");
    const loaded = loadContentTask(task.id);

    expect(loaded).not.toBeNull();
    expect(loaded?.topic).toBe("load test");
    expect(loaded?.id).toBe(task.id);
  });

  it("should return null for non-existent task", () => {
    const loaded = loadContentTask("non-existent-id");
    expect(loaded).toBeNull();
  });
});

describe("Content Pipeline - State Machine", () => {
  beforeEach(setupTestDirs);
  afterEach(cleanupTestDirs);

  it("should transition from created to researching", () => {
    const task = createContentTask("state test", "test-repo");
    expect(task.status).toBe("created");

    task.status = "researching";
    saveContentTask(task);

    const loaded = loadContentTask(task.id);
    expect(loaded?.status).toBe("researching");
  });

  it("should track verification attempts", () => {
    const task = createContentTask("verify test", "test-repo");
    expect(task.verificationAttempts).toBe(0);

    task.verificationAttempts = 1;
    task.lastVerification = { confidence: 65, corrections: ["Fix claim 1"] };
    saveContentTask(task);

    const loaded = loadContentTask(task.id);
    expect(loaded?.verificationAttempts).toBe(1);
    expect(loaded?.lastVerification?.confidence).toBe(65);
    expect(loaded?.lastVerification?.corrections).toEqual(["Fix claim 1"]);
  });

  it("should handle failed state", () => {
    const task = createContentTask("fail test", "test-repo");
    task.status = "failed";
    task.error = "Research timeout";
    saveContentTask(task);

    const loaded = loadContentTask(task.id);
    expect(loaded?.status).toBe("failed");
    expect(loaded?.error).toBe("Research timeout");
  });
});

describe("Content Pipeline - Draft Structure", () => {
  beforeEach(setupTestDirs);
  afterEach(cleanupTestDirs);

  it("should create draft with claims section", () => {
    const draft = {
      title: "Test Post",
      content: "This is test content about the topic.",
      claims: [
        "Claim 1 about specific code",
        "Claim 2 about file paths",
      ],
    };

    const draftPath = join(TEST_DRAFTS_DIR, "test-draft.json");
    writeFileSync(draftPath, JSON.stringify(draft, null, 2));

    const loaded = JSON.parse(readFileSync(draftPath, "utf-8"));
    expect(loaded.title).toBe("Test Post");
    expect(loaded.claims).toHaveLength(2);
    expect(loaded.claims[0]).toContain("Claim 1");
  });

  it("should link draft to task", () => {
    const task = createContentTask("draft link test", "test-repo");
    const draftPath = join(TEST_DRAFTS_DIR, `${task.id}.json`);

    const draft = { title: "Linked Draft", content: "Content", claims: [] };
    writeFileSync(draftPath, JSON.stringify(draft, null, 2));

    task.draftPath = draftPath;
    task.status = "verifying";
    saveContentTask(task);

    const loaded = loadContentTask(task.id);
    expect(loaded?.draftPath).toBe(draftPath);
    expect(existsSync(loaded?.draftPath || "")).toBe(true);
  });
});

describe("executePlan", () => {
  const plan: RoutingResult = {
    success: true, reasoning: "Render a chart and video", confidence: 1, isMultiPipeline: true,
    steps: [
      { pipelineId: "dataviz", input: "chart", reason: "plot", outputFormat: "png", params: { type: "bar" } },
      { pipelineId: "remotion", input: "video", reason: "animate", outputFormat: "mp4", params: { compositionId: "Preview" } },
    ],
  };
  const context = { serviceUrl: "https://render.invalid", project: "sample" };

  it("posts the steps in order and returns each render in that order", async () => {
    const request = spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(Response.json({ outputPath: "chart.png", qualityPassed: true }))
      .mockResolvedValueOnce(Response.json({ outputPath: "clip.mp4" }));
    try {
      const result = await executePlan(plan, context);
      expect(request.mock.calls.map(([url, options]) => [
        url, options?.method, JSON.parse(options?.body as string),
      ])).toEqual([
        ["https://render.invalid/api/dataviz/render", "POST", { type: "bar", format: "linkedin", project: "sample" }],
        ["https://render.invalid/api/remotion/render", "POST", { compositionId: "Preview", inputProps: {} }],
      ]);
      expect(result.success).toBe(true);
      expect(result.outputs).toHaveLength(2);
      expect(result.outputs[0]).toMatchObject({ pipelineId: "dataviz", outputPath: "chart.png", mimeType: "image/png", qualityScore: 1 });
      expect(result.outputs[1]).toMatchObject({ pipelineId: "remotion", outputPath: "clip.mp4", mimeType: "video/mp4" });
    } finally {
      request.mockRestore();
    }
  });

  it("stops at the failed render and keeps only completed outputs", async () => {
    const request = spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(Response.json({ outputPath: "chart.png" }))
      .mockResolvedValueOnce(Response.json({ status: "failed", error: "bad frame" }));
    try {
      const result = await executePlan({ ...plan, steps: [...plan.steps, plan.steps[0]] }, context);
      expect(request).toHaveBeenCalledTimes(2);
      expect(result.success).toBe(false);
      expect(result.error).toBe("Step remotion failed: bad frame");
      expect(result.outputs.map(output => output.outputPath)).toEqual(["chart.png"]);
    } finally {
      request.mockRestore();
    }
  });
});

describe("Content Pipeline - Concurrent Handling", () => {
  beforeEach(setupTestDirs);
  afterEach(cleanupTestDirs);

  it("should create multiple tasks with unique IDs", () => {
    const task1 = createContentTask("topic 1", "repo-1");
    const task2 = createContentTask("topic 2", "repo-2");
    const task3 = createContentTask("topic 3", "repo-3");

    expect(task1.id).not.toBe(task2.id);
    expect(task2.id).not.toBe(task3.id);
    expect(task1.id).not.toBe(task3.id);
  });

  it("should independently track task states", () => {
    const task1 = createContentTask("concurrent 1", "test-repo");
    const task2 = createContentTask("concurrent 2", "test-repo");

    task1.status = "researching";
    saveContentTask(task1);

    task2.status = "verifying";
    saveContentTask(task2);

    const loaded1 = loadContentTask(task1.id);
    const loaded2 = loadContentTask(task2.id);

    expect(loaded1?.status).toBe("researching");
    expect(loaded2?.status).toBe("verifying");
  });
});
