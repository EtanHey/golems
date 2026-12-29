import { testBun } from "@golems/shared/test-bun";
import { join } from "node:path";

export const CLI = join(import.meta.dir, "..", "index.ts");

export async function run(...args: string[]) {
  const proc = Bun.spawn([...testBun, CLI, ...args], {
    env: { PATH: process.env.PATH },
    stdout: "pipe",
    stderr: "pipe",
  });
  const [stdout, stderr, exitCode] = await Promise.all([
    new Response(proc.stdout).text(),
    new Response(proc.stderr).text(),
    proc.exited,
  ]);
  return { stdout, stderr, exitCode };
}
