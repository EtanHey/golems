const table = "shell_environment_policy";
const key = "ignore_default_excludes";
export const ENV_SCRUB_OVERRIDE = `Refusing Codex config: ${table}.${key} = true (explicit override)`;

export function envScrubState(policy) {
  if (policy === undefined) return "missing";
  if (!policy || typeof policy !== "object" || Array.isArray(policy)) return "invalid";
  if (!Object.hasOwn(policy, key)) return "missing";
  if (policy[key] === false) return "ok";
  if (policy[key] === true) return "overridden";
  return "invalid";
}

// Keep comments, line endings and unrelated config bytes. The real parser
// confirms each insertion landed in the base table, including TOML lookalikes
// inside strings or nested tables.
export function addEnvScrub(text, readState) {
  const newline = text.includes("\r\n") ? "\r\n" : "\n";
  const assignment = `${key} = false`;
  const insert = (at, addition) => text.slice(0, at) + addition + text.slice(at);
  const lineBreak = text && !text.endsWith("\n") ? newline : "";
  const candidates = [
    `${text}${lineBreak}${text ? newline : ""}[${table}]${newline}${assignment}${newline}`,
    `${table}.${assignment}${newline}${text}`,
  ];
  // Include quoted keys with TOML escapes. The parser checks their identity.
  const tableKey = String.raw`(?:shell_environment_policy|"[^\r\n]*?"|'[^'\r\n]*')`;
  const header = new RegExp(String.raw`^[ \t]*\[[ \t]*${tableKey}[ \t]*\][ \t]*(?:#[^\r\n]*)?(?:\r?\n|$)`, "gm");
  for (const match of text.matchAll(header)) {
    const at = match.index + match[0].length;
    candidates.push(insert(at, `${match[0].endsWith("\n") ? "" : newline}${assignment}${newline}`));
  }
  const inline = new RegExp(String.raw`^[ \t]*${tableKey}[ \t]*=[ \t]*\{`, "gm");
  for (const match of text.matchAll(inline)) {
    const at = match.index + match[0].length;
    const separator = /^[ \t]*}/.test(text.slice(at)) ? "" : ", ";
    candidates.push(insert(at, ` ${assignment}${separator}`));
  }
  for (const updated of candidates) {
    if (readState(updated) === "ok") return updated;
  }
  throw new Error(`Cannot add Codex ${table}.${key} safely; refusing installation`);
}
