import { spawnSync } from "node:child_process";
import { closeSync, constants, openSync } from "node:fs";
import { relative } from "node:path";
import { fileURLToPath } from "node:url";

const helper = fileURLToPath(new URL("./rollup-native.py", import.meta.url));

// Node's renameSync can replace even an empty directory. Never emulate
// no-replace with a check followed by rename, including during recovery.
export function withRollupLock(docs, run) {
  const fd = openSync(docs, constants.O_RDONLY | constants.O_DIRECTORY | constants.O_NOFOLLOW);
  function native(...args) {
    const result = spawnSync("python3", ["-I", "-B", "-S", helper, ...args], {
      stdio: ["ignore", "ignore", "pipe", fd], encoding: "utf8",
    });
    if (result.error || result.status !== 0) {
      const reason = result.error?.message || result.stderr.trim().split("\n").at(-1) || result.signal;
      if (args[0] !== "lock") throw new Error(reason);
      if (/^E(AGAIN|WOULDBLOCK)\b/.test(reason)) {
        throw new Error("Another rollup is running. Wait for it to finish and retry --apply.");
      }
      throw new Error(`Rollup requires Python 3 and exclusive rename (${reason}). Check both before retrying --apply.`);
    }
  }
  try {
    native("lock");
    const operation = (name) => (from, to) => native(name, relative(docs, from), relative(docs, to));
    return run({ renameExclusive: operation("rename-exclusive"), linkExclusive: operation("link-exclusive") });
  } finally {
    closeSync(fd);
  }
}
