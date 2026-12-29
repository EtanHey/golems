import { dlopen } from "bun:ffi";
import { rename } from "node:fs/promises";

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
  if (process.platform !== "linux") return -1;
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

export async function replaceSkillDirectory(next: string, current: string, old: string) {
  try {
    if (exchange(next, current) === 0) return;
  } catch {
    // This system has no such library or call, for example musl Linux.
  }
  // Move the old tree aside, then the new one in. A real refusal (permission,
  // full disk) fails these moves too and is reported with its own error code.
  // A kill in between leaves no skill, which the next ordinary install fills.
  await rename(current, old);
  try {
    await rename(next, current);
  } catch (error) {
    await rename(old, current).catch(() => {
      throw new Error(`The previous copy of ${current} is kept at ${old} (${error}). Move it back or install again.`);
    });
    throw error;
  }
}
