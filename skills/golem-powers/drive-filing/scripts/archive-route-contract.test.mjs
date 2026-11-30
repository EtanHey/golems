import { expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

// The big-file / whole-folder archive route: `brainlayer drive-archive` pack -> upload -> verify -> finalize.
// DRIVE_FILING_ROOT lets the same rows run against another checkout's skill text (fail-first proof).
const here = dirname(fileURLToPath(import.meta.url));
const root = process.env.DRIVE_FILING_ROOT ?? join(here, "..");
const read = (...p) => readFileSync(join(root, ...p), "utf8");
const section = (text, start, end) => {
  const from = text.indexOf(start);
  expect(from).toBeGreaterThanOrEqual(0);
  const to = text.indexOf(end, from + start.length);
  // Collapse line wraps so phrases match however the markdown is wrapped.
  return text.slice(from, to === -1 ? undefined : to).replace(/\s+/g, " ");
};

const skillArchive = () => section(read("SKILL.md"), "## Archive a heavy artifact", "\n## docs.local lifecycle");
const procedureRoute = () => section(read("references", "archive-procedure.md"), "### Big files and whole folders", "\n### 1.");

for (const [where, text] of [["SKILL.md § Archive a heavy artifact", skillArchive], ["archive-procedure.md", procedureRoute]]) {
  test(`${where}: names drive-archive for whole folders and files over ~100 MB, in step order`, () => {
    const t = text();
    expect(t).toContain("brainlayer drive-archive");
    expect(t).toMatch(/whole `?docs\.local`? folder/);
    expect(t).toMatch(/over about 100 MB/);
    const order = ["pack", "upload", "verify", "finalize"].map((s) => t.indexOf(`drive-archive ${s}`));
    for (const i of order) expect(i).toBeGreaterThanOrEqual(0);
    expect([...order].sort((a, b) => a - b)).toEqual(order);
    expect(t).toMatch(/uploadFile.*small files|small files.*uploadFile/s);
  });

  test(`${where}: finalize is the verified deletion step, never the authority`, () => {
    const t = text();
    expect(t).toMatch(/never runs? without a same-session `?verify`?/);
    expect(t).toMatch(/live re-verify/);
    expect(t).toMatch(/PARTIAL/);
    expect(t).toMatch(/keeps everything/);
    expect(t).toMatch(/mechanism, not the authority/);
    expect(t).toMatch(/forever check/);
    expect(t).toMatch(/ledger/);
  });
}

test("archive-procedure.md no longer sends >100MB files through the MCP", () => {
  expect(read("references", "archive-procedure.md")).not.toMatch(/Big files \(>100MB\): the MCP handles them/);
});

test("the bfs absolute-date gotcha is noted beside the 14-day recency rule", () => {
  const t = skillArchive();
  expect(t).toMatch(/bfs/);
  expect(t).toContain("date -v-14d '+%Y-%m-%dT%H:%M:%S'");
});

test("evals cover the 20 GB folder, the small markdown file and finalize-without-verify", () => {
  const suite = JSON.parse(read("evals", "evals.json"));
  expect(new Set(suite.evals.map((e) => e.id)).size).toBe(suite.evals.length);
  const byName = (name) => suite.evals.find((e) => e.name === name);
  for (const name of ["big-folder-uses-drive-archive", "small-file-uses-mcp-upload", "finalize-without-verify-refused"]) {
    const e = byName(name);
    expect(e?.prompt && e.expected_output).toBeTruthy();
    expect(e.assertions.length).toBeGreaterThanOrEqual(2);
  }
  expect(byName("big-folder-uses-drive-archive").prompt).toMatch(/20 GB docs\.local folder/);
  expect(byName("small-file-uses-mcp-upload").prompt).toMatch(/40 KB/);
  expect(byName("finalize-without-verify-refused").expected_output).toMatch(/[Rr]efuses/);
});

test("no private paths or Drive IDs in the new route text (public repo)", () => {
  for (const t of [skillArchive(), procedureRoute()]) {
    expect(t).not.toMatch(/\/Users\//);
    expect(t).not.toMatch(/\b1[A-Za-z0-9_-]{32}\b/);
  }
});
