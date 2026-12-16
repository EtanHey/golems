import { afterEach, expect, test } from "bun:test";
import { execFileSync, spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, truncateSync, utimesSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const script = join(import.meta.dir, "../../../../scripts/git-fetch-bloat-check");
let home: string;
function fixture() {
  home = mkdtempSync(join(tmpdir(), "fetch check-"));
  const repo = join(home, "Gits", "a repo");
  execFileSync("git", ["init", "-q", repo], { env: { HOME: home, PATH: process.env.PATH } });
  return join(repo, ".git");
}
afterEach(() => rmSync(home, { recursive: true, force: true }));

function scan(status: number, ...args: string[]) {
  const result = spawnSync(script, args, { encoding: "utf8", env: { HOME: home, PATH: process.env.PATH } });
  if (result.error) throw result.error;
  expect(result.stderr).toBe("");
  expect(result.status).toBe(status);
  return result.stdout;
}

test("temporary packs trigger on aggregate bytes or age", () => {
  const pack = join(fixture(), "objects/pack/tmp_pack_a");
  writeFileSync(pack, "");
  truncateSync(pack, 999_999_999);
  expect(scan(0)).toBe("");
  writeFileSync(pack + "b", "x");
  expect(JSON.parse(scan(1, "--json"))[0].bytes).toBe(1_000_000_000);
  truncateSync(pack);
  utimesSync(pack, 1, 1);
  expect(scan(1)).toContain("tmp_pack");
});

test("only stale T3 directories and at least 200 packs trigger", () => {
  const objects = join(fixture(), "objects");
  const dir = join(objects, "tmp_objdir-t3code-test");
  mkdirSync(dir);
  for (let i = 1; i < 200; i++) writeFileSync(join(objects, "pack", i + ".pack"), "");
  expect(scan(0)).toBe("");
  utimesSync(dir, 1, 1);
  expect(scan(1)).toContain("tmp_objdir-t3code");
  writeFileSync(join(objects, "pack/200.pack"), "");
  expect(scan(1)).toContain("packs=200");
});

test("only a wildcard remote at 5000 refs warns, with success status", () => {
  const git = fixture();
  const refs = Array.from({ length: 5000 }, (_, i) => `${"a".repeat(40)} refs/remotes/upstream/${i}\n`);
  const config = (src: string) => writeFileSync(join(git, "config"),
    `[remote "upstream"]\n fetch = +refs/heads/${src}:refs/remotes/upstream/${src}\n`);
  config("*");
  writeFileSync(join(git, "packed-refs"), refs.slice(1).join(""));
  expect(scan(0)).toBe("");
  writeFileSync(join(git, "packed-refs"), refs.join(""));
  expect(scan(0, join(git, ".."))).toContain("WARN");
  expect(JSON.parse(scan(0, "--json"))).toMatchObject([{ remote: "upstream", refs: 5000 }]);
  config("main");
  expect(scan(0)).toBe("");
});
