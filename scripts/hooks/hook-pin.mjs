// Checkout hook paths and hooks-live pin validation.
import { existsSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { die, gitProcess } from "./install-basics.mjs";

export const checkoutHooksDir = () => path.join(homedir(), ".claude", "hooks");
export const pinRecord = () => path.join(checkoutHooksDir(), "golems-hooks-live.sha");
export const recordedPin = () => existsSync(pinRecord()) ? readFileSync(pinRecord(), "utf8").trim() : null;

export function checkPin(o, live, sha) {
  const recorded = o.update ? null : recordedPin();
  let problem;
  if (recorded !== null && recorded !== sha) {
    problem = `hooks-live HEAD ${sha} is not the recorded pin ${recorded}; inspect ${live} or run --update`;
  } else if (gitProcess(o.repo, ["merge-base", "--is-ancestor", sha, "refs/remotes/origin/master"]).status !== 0) {
    problem = `${o.update ? "update target" : "hooks-live HEAD"} ${sha} is not on origin/master; inspect ${live} or run --update`;
  }
  if (!problem) return;
  if (o.apply) die(`REFUSED: ${problem}`);
  console.log(`WARN ${problem}; --apply will refuse.`);
}
