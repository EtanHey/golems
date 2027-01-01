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
  test(`${where}: finalize is the verified deletion step, never the authority`, () => {
    const t = text();
    expect(t).toMatch(/never runs? without a same-session `?verify`?/);
    expect(t).toMatch(/live re-verify/);
    expect(t).toMatch(/mechanism, not the authority/);
    expect(t).toMatch(/identified owner/);
    expect(t).toMatch(/forever check/);
    expect(t).toMatch(/ledger/);
  });

  // r1 F1 (#1919 drive_archive.py:1435-1464, 1626-1627, 1699-1735): PARTIAL is not all-or-nothing.
  test(`${where}: finalize outcomes match #1919 (REFUSED removes nothing; PARTIAL still removes matching entries)`, () => {
    const t = text();
    expect(t).toMatch(/REFUSED, exit 2, nothing removed/);
    expect(t).toMatch(/PARTIAL, exit 1/);
    expect(t).toMatch(/matching entries are still removed/);
    expect(t).toMatch(/local archive, listing and sha256 are kept/);
    expect(t).toMatch(/exclusive access fails, nothing is removed/);
    expect(t).not.toMatch(/keeps everything/);
  });

  // r1 F2 + F3: a single big file holds at the gate; never pack or finalize its parent.
  test(`${where}: the credential gate's 64 MiB bound HOLDs a single big file; the gate is never replaced`, () => {
    const t = text();
    expect(t).toMatch(/64 MiB/);
    expect(t).toMatch(/HOLDs? the whole run/);
    expect(t).toMatch(/single file over about 100 MB/);
    expect(t).toMatch(/[Nn]ever pack or finalize its parent/);
    expect(t).toMatch(/`upload` \+ `verify` only/);
    expect(t).toMatch(/separate(ly authorized)? cleanup/);
    expect(t).toMatch(/never replace the gate/);
  });
}

test("evals cover the 20 GB folder, the small markdown file and finalize-without-verify", () => {
  const suite = JSON.parse(read("evals", "evals.json"));
  expect(new Set(suite.evals.map((e) => e.id)).size).toBe(suite.evals.length);
  const byName = (name) => suite.evals.find((e) => e.name === name);
  for (const name of ["big-folder-uses-drive-archive", "small-file-uses-mcp-upload", "finalize-without-verify-refused", "standalone-large-file-holds"]) {
    const e = byName(name);
    expect(e?.prompt && e.expected_output).toBeTruthy();
    expect(e.assertions.length).toBeGreaterThanOrEqual(2);
  }
  expect(byName("big-folder-uses-drive-archive").prompt).toMatch(/20 GB docs\.local folder/);
  expect(byName("small-file-uses-mcp-upload").prompt).toMatch(/40 KB/);
  expect(byName("finalize-without-verify-refused").expected_output).toMatch(/[Rr]efuses/);
  // r1 F1: no eval may require the false all-or-nothing guarantee.
  for (const name of ["big-folder-uses-drive-archive", "finalize-without-verify-refused"]) {
    const e = JSON.stringify(byName(name));
    expect(e).not.toMatch(/keeps everything/);
    expect(e).toMatch(/matching entries/);
  }
  // r1 F2/F3: a standalone big file holds at the gate and its parent is never packed.
  const solo = JSON.stringify(byName("standalone-large-file-holds"));
  for (const s of ["64 MiB", "HOLD", "parent"]) expect(solo).toContain(s);
});

test("no private paths or Drive IDs in the new route text (public repo)", () => {
  for (const t of [skillArchive(), procedureRoute()]) {
    expect(t).not.toMatch(/\/Users\//);
    expect(t).not.toMatch(/\b1[A-Za-z0-9_-]{32}\b/);
  }
});
