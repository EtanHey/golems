import { dlopen } from "bun:ffi";
import { rename, rm } from "node:fs/promises";

// rename(2) cannot replace a nonempty directory. These two platforms can
// exchange directories in one operation, leaving the old tree at "next".
function exchange(next: string, current: string): number {
  const from = Buffer.from(next + "\0");
  const to = Buffer.from(current + "\0");
  if (process.platform === "darwin") {
    const libc = dlopen("/usr/lib/libSystem.B.dylib", {
      renamex_np: { args: ["ptr", "ptr", "u32"], returns: "i32" },
    });
    try {
      return libc.symbols.renamex_np(from, to, 2 /* RENAME_SWAP */);
    } finally {
      libc.close();
    }
  }
  const libc = dlopen("libc.so.6", {
    renameat2: { args: ["i32", "ptr", "i32", "ptr", "u32"], returns: "i32" },
  });
  try {
    const cwd = -100; // AT_FDCWD
    return libc.symbols.renameat2(cwd, from, cwd, to, 2 /* RENAME_EXCHANGE */);
  } finally {
    libc.close();
  }
}

export async function replaceSkillDirectory(next: string, current: string) {
  if (process.platform === "darwin" || process.platform === "linux") {
    if (exchange(next, current) !== 0) {
      throw new Error(`Cannot exchange directories at ${current}. Previous skill unchanged.`);
    }
    return;
  }

  // On platforms without directory exchange, keep the backup outside
  // scratch so a failed rollback can never delete the original.
  const backup = `${current}.previous-${crypto.randomUUID()}`;
  await rename(current, backup);
  try {
    await rename(next, current);
  } catch (error) {
    try {
      await rename(backup, current);
    } catch {
      throw new Error(`Could not restore ${current}. Previous skill saved at ${backup}`, { cause: error });
    }
    throw error;
  }
  await rm(backup, { recursive: true });
}
