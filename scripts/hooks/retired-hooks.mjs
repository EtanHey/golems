import path from "node:path";

export const retiredList = "standards/retired-layers.json";
export function retiredHookNames(text) {
  if (text === null) return new Set(); // Older pins predate the list.
  const { layers } = JSON.parse(text);
  return new Set(layers.flatMap(({ hooks = [] }) => {
    if (!Array.isArray(hooks) || hooks.some(name => typeof name !== "string" || !/^[\w-][\w.-]*$/.test(name)))
      throw new Error("invalid hooks in " + retiredList + ": expected a list of file names");
    return hooks;
  }));
}

export const INTERPRETER = /^(python[0-9.]*|node|bun|bash|sh|zsh)$/;
// Match a literal executable or script operand. Never search arguments for a filename.
export function retiredScript(command, dir, names) {
  if (!names?.size || typeof command !== "string") return;
  const words = command.trim().match(/"[^"]*"(?=\s|$)|'[^']*'(?=\s|$)|\S+/g)?.map(word => word.replace(/^(['"])(.*)\1$/, "$2"));
  if (!words) return;
  let script = words[0];
  if (INTERPRETER.test(path.basename(script))) {
    let i = 1;
    if (path.basename(script).startsWith("python")) while (/^-[BIOSsuE]+$/.test(words[i])) i++;
    if (words[i] === "--") i++;
    script = words[i];
  }
  if (!script) return;
  const name = path.basename(script);
  if (names.has(name) && script === path.join(dir, name)) return name;
}

export const handlersOf = (group) => (Array.isArray(group?.hooks) ? group.hooks : []);
// Preserve mixed groups and pre-existing empty or malformed foreign entries (#661).
export function withoutRetired(hooks, retired) {
  const drop = new Set(retired.map((r) => `${r.event}\0${r.command}`));
  for (const event of new Set(retired.map((r) => r.event))) {
    if (!Array.isArray(hooks[event])) continue;
    let emptied = false;
    hooks[event] = hooks[event].flatMap((g) => {
      const kept = handlersOf(g).filter((h) => !drop.has(`${event}\0${String(h?.command ?? "")}`));
      if (kept.length === handlersOf(g).length) return [g];
      if (kept.length) return [{ ...g, hooks: kept }];
      emptied = true;
      return [];
    });
    if (emptied && hooks[event].length === 0) delete hooks[event];
  }
  return hooks;
}
