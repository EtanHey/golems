import os from "node:os";
import path from "node:path";
import { readEnv } from "../narrationlayer/src/core/env.js";
import { findProfile as findUpstreamProfile } from "../narrationlayer/profiles.js";
export { qwenConfigFromProfile, warnIfNonAcceptedProfile } from "../narrationlayer/profiles.js";

export function findProfile(id: string, cwd?: string) {
  // SPOKENLAYER_ROOT wins when set; NARRATIONLAYER_ROOT is the deprecated fallback.
  const root = readEnv("ROOT");
  const configured = root?.startsWith("~/") ? path.join(os.homedir(), root.slice(2)) : root;
  return findUpstreamProfile(id, configured ? path.resolve(configured) : cwd);
}
