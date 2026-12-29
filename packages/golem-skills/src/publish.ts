import { dlopen } from "bun:ffi";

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

export function replaceSkillDirectory(next: string, current: string) {
  // Two renames would strand the installed skill if interrupted between them.
  const message = `Cannot safely replace ${current} here, so retry skills install with --skills-dir pointing to a new folder.`;
  try {
    if (exchange(next, current) === 0) return;
  } catch (cause) {
    throw new Error(message, { cause });
  }
  throw new Error(message);
}
