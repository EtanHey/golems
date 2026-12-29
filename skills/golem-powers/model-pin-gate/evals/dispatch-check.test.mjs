// Run: bun test ./skills/golem-powers/model-pin-gate/evals/dispatch-check.test.mjs
// Every payload goes to the real hook over stdin. MODEL_PIN_GATE_HOOK points the
// suite at another copy (the base, where every refusal below must fail).
import { afterAll, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { chmodSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const HOOK = process.env.MODEL_PIN_GATE_HOOK || path.join(here, "../scripts/model-pin-gate-hook.mjs");
const dir = mkdtempSync(path.join(tmpdir(), "dispatch-check-"));
afterAll(() => rmSync(dir, { recursive: true, force: true }));

const file = (name, text) => {
  const at = path.join(dir, name);
  writeFileSync(at, text);
  return at;
};
const BRIEF = file("brief.md", "# Work\nReport to /collab.md, not to the lead thread.\n");
const SILENT = file("silent.md", "# Work\nDo the thing.\n");
const GONE = path.join(dir, "gone.md");
const REPORT = "Report to /collab.md, not to the lead thread.";

const CLAUDE = { providerInstanceId: "claudeAgent", model: "claude-opus-5-6", options: { effort: "medium" } };
const codex = (options, extra = {}) => ({ providerInstanceId: "codex-worker", model: "gpt-6-luna", options, ...extra });

function hook(payload) {
  const env = { PATH: process.env.PATH ?? "", HOME: process.env.HOME ?? "", T3CODE_THREAD_ID: "" };
  const run = spawnSync("node", [HOOK], { input: JSON.stringify(payload), encoding: "utf8", env });
  expect(run.status).toBe(0);
  return JSON.parse(run.stdout);
}
const call = (input, tool_name = "mcp__t3-code__delegate_task") =>
  hook({ hook_event_name: "PreToolUse", tool_name, tool_input: { title: "skillcreator-w93 build", task: `Read and follow ${BRIEF}. ${REPORT}`, target: CLAUDE, ...input } });

const refuses = (input, ...parts) => {
  const out = call(input);
  expect(out.decision).toBe("block");
  for (const part of parts) expect(out.reason).toContain(part);
  return out.reason;
};
const allows = (input) => expect(call(input)).toEqual({});
const notes = (input) => {
  const out = call(input);
  expect(out.decision).toBeUndefined();
  return out.hookSpecificOutput?.additionalContext ?? "";
};

const USE_DEFAULT = 'target.options.serviceTier: "default"';

test("refuses elevated service on every accepted target shape", () => {
  refuses({ target: codex({ serviceTier: "priority" }) }, "serviceTier asks for elevated", USE_DEFAULT);
  refuses({ target: codex([{ id: "serviceTier", value: "ultrafast" }]) }, USE_DEFAULT);
  refuses({ target: JSON.stringify(codex({ serviceTier: "priority" })) }, USE_DEFAULT);
  refuses({ target: { providerInstanceId: "cursor", options: { fastMode: true } } }, "target.options.fastMode: false");
  refuses({ target: { ...CLAUDE, options: { fastMode: true } } }, "remove it when the model does not list fastMode");
  refuses({ target: codex({ serviceTier: "default", fastMode: true }) }, "Remove target.options.fastMode", USE_DEFAULT);
});

test("refuses a Codex child with no service tier", () => {
  for (const options of [undefined, {}, [], { reasoningEffort: "high" }, { serviceTier: null }]) {
    refuses({ target: codex(options) }, "serviceTier is missing", USE_DEFAULT);
  }
  refuses({ target: { driverKind: "codex" } }, USE_DEFAULT);
  refuses({ target: codex({}, { environmentId: "other-mac" }) }, USE_DEFAULT);
  expect(call({ target: codex({}) }, "mcp__t3_code__delegate_task").decision).toBe("block");
});

test("refuses a brief that is not on this Mac, naming its path", () => {
  refuses({ task: `Read and follow ${GONE}. ${REPORT}` }, "task names a brief", GONE, "target.environmentId");
  refuses({ task: `You are the builder.\n- First read and follow \`${GONE}\`` }, GONE);
  refuses({ task: `Read and follow "${dir}/not here.md". Then stop.` }, `${dir}/not here.md`);
  const both = refuses({ target: codex({}), task: `Read and follow ${GONE}` }, USE_DEFAULT, GONE);
  expect(both.match(/DISPATCH-CHECK/g)).toHaveLength(1);
});

test("allows ordinary dispatches with no output at all", () => {
  allows({});
  allows({ target: { ...CLAUDE, options: { effort: "medium", fastMode: false } } });
  allows({ target: codex({ serviceTier: "default", reasoningEffort: "high" }) });
  // No target at all inherits the seat's model: the spawn-pin rule refuses it, the dispatch rules say nothing.
  expect(refuses({ target: undefined }, "MODELPIN_SPAWN_UNPINNED")).not.toContain("DISPATCH-CHECK refused");
  allows({ task: `Summarise the open PRs. ${REPORT}` });
  allows({ task: `Read and follow ${BRIEF}` }); // the brief holds the report line
  allows({ target: { ...CLAUDE, environmentId: "other-mac" }, task: `Read and follow ${GONE}. ${REPORT}` });
});

test("allows a path it cannot be sure is an existing brief", () => {
  for (const task of [
    `Write a doc that says "Read and follow ${GONE}".`,
    `Never read and follow ${GONE}.`,
    `Tell your reviewer: Read and follow ${GONE}.`,
    `Read and follow ${GONE} if it exists.`,
    `Read and follow ${dir}/<lane>.md.`,
    "Read and follow docs/relative.md.",
    `Read and follow ${dir}/My Plans/gone.md.`,
    `Example brief:\n\`\`\`\nRead and follow ${GONE}\n\`\`\``,
    `Write your findings to ${GONE}.`,
  ]) allows({ task: `${REPORT}\n${task}` });
});

test("allows when words follow the path in the same sentence", () => {
  for (const rest of [", if it exists.", ", then stop.", "; skip it when absent.", " and report back.", "\nif it exists.", "\nONLY if it exists.", "\r\n- unless it is absent"]) {
    allows({ task: `${REPORT}\nRead and follow ${GONE}${rest}` });
    allows({ task: `${REPORT}\nRead and follow \`${GONE}\`${rest}` });
  }
  // A full stop, a blank line or the end of the task ends the text for certain.
  for (const rest of ["", "\n", ".", ".\nThen stop.", ". Then stop.", "\n\nThen stop.", "\r\n\r\nThen stop."]) {
    refuses({ task: `${REPORT}\nRead and follow ${GONE}${rest}` }, GONE);
  }
});

test("allows a list of paths and looks only at the first instruction", () => {
  allows({ task: `${REPORT}\nRead and follow ${GONE},${dir}/other.md.` });
  allows({ task: `${REPORT}\nRead and follow "${GONE},${dir}/other.md".` });
  allows({ task: `Read and follow ${BRIEF}. Read and follow ${GONE}.` });
});

test("a very long task is checked in linear time", async () => {
  const { checkDispatch } = await import(path.join(path.dirname(HOOK), "../src/dispatch-check.mjs"));
  const payload = (task) => ({ tool_name: "mcp__t3-code__delegate_task", tool_input: { target: CLAUDE, task } });
  const many = Array.from({ length: 8000 }, (_, i) => `Read and follow /gone/${i}.md.`).join("\n");
  for (const task of [many, `${" ".repeat(200_000)}Read and follow ${GONE}`, `Read and follow /${".md".repeat(70_000)}`]) {
    const started = performance.now();
    checkDispatch(payload(task));
    expect(performance.now() - started).toBeLessThan(100); // a few ms measured
  }
});

test("allows a path the task names twice", () => {
  allows({ task: `${REPORT}\nPut the plan in ${GONE}. Read and follow ${GONE}.` });
  allows({ task: `${REPORT}\nRead and follow ${GONE}. Keep ${GONE} up to date.` });
});

test("allows when the worker is told to make a file first", () => {
  allows({ task: `${REPORT}\nCreate ${GONE}. Read and follow ${GONE}.` });
  for (const make of ["Create", "Write", "Save", "Generate", "Start by writing"]) {
    allows({ task: `${REPORT}\n${make} the plan as gone.md. Read and follow ${GONE}.` });
  }
  // Only words before the phrase count.
  refuses({ task: `Read and follow ${GONE}. Write your findings down. ${REPORT}` }, GONE);
});

test("a brief it is not permitted to look at is not called missing", () => {
  const locked = path.join(dir, "locked");
  mkdirSync(locked);
  writeFileSync(path.join(locked, "b.md"), "x");
  chmodSync(locked, 0o000);
  try {
    allows({ task: `Read and follow ${locked}/b.md. ${REPORT}` });
    allows({ task: `Read and follow ${locked}/b.md` });
  } finally {
    chmodSync(locked, 0o700);
  }
});

test("notes a missing report line or seat prefix without refusing", () => {
  expect(notes({ task: `Read and follow ${SILENT}` })).toContain("where to report");
  expect(notes({ task: "Count the files." })).toContain("where to report");
  for (const title of [undefined, "", "Build the thing"]) expect(notes({ title })).toContain("no seat prefix");
  expect(notes({ title: undefined, task: "Count the files." })).not.toContain("\n");
  // A brief on the other Mac cannot be read from here, so nothing is claimed about it.
  allows({ target: { ...CLAUDE, environmentId: "other-mac" }, task: `Read and follow ${GONE}` });
});

test("a target it cannot read gets the dispatch note and counts as unpinned", () => {
  const reason = refuses({ target: "{broken" }, "MODELPIN_SPAWN_UNPINNED");
  expect(reason).toContain("its rules were not checked");
  expect(reason).not.toContain("DISPATCH-CHECK refused");
});

test("a refusal still shows a failed model check and the notes", () => {
  const refused = (transcript_path) => hook({ tool_name: "mcp__t3-code__delegate_task", transcript_path,
    tool_input: { target: { ...CLAUDE, options: { fastMode: true } }, task: "Count files" } });
  const out = refused(GONE);
  expect(out.decision).toBe("block");
  expect(out.reason).toContain("target.options.fastMode"); // the agent sees the reason
  expect(out.reason).toContain("the model safety check could not run");
  expect(out.reason).toContain("no seat prefix");
  expect(out.reason).toContain("where to report");
  expect(out.systemMessage).toContain("the model safety check could not run"); // the user sees this
  expect(JSON.stringify(out)).not.toContain("allowing this action");
  // A model check that ran is not reported as failed.
  expect(JSON.stringify(refused(""))).not.toContain("could not run");
});

test("a failure in one check does not hide the other", () => {
  const payload = (tool_input, more) => ({ tool_name: "mcp__t3-code__delegate_task", tool_input, ...more });
  // unreadable transcript: the model check cannot run, the dispatch check still refuses
  expect(hook(payload({ target: codex({}), task: "x" }, { transcript_path: GONE })).reason).toContain(USE_DEFAULT);
  // both refuse: both reasons are shown
  const both = hook(payload({ target: { model: "claude-fable-5-2", options: { fastMode: true } }, task: "x" }));
  expect(both.reason).toContain("MODELPIN_FABLE_BELOW_APEX");
  expect(both.reason).toContain("fastMode");
});

test("the dispatch rules leave other tools untouched", () => {
  for (const tool of ["Agent", "mcp__t3-code__create_threads", "mcp__t3-code__t3_thread_send"]) {
    expect(call({ model: "sonnet", target: codex({ serviceTier: "priority" }), title: "x" }, tool)).toEqual({});
  }
});

// A speed or defect brief asks for its measurement first and for the equal-output check.
const STEP = "Step 0: profile each stage on the unmodified code.";
const EQUAL = "Equal output: diff the output of the old and new code on the same input.";
const STEP_ASK = "Step 0: (what the worker measures";
const EQUAL_ASK = "Equal output: (how the worker shows";
const NO_KIND = "nor its brief has a Kind: line";
const briefOf = (name, ...lines) => file(name, `# Work\n${lines.join("\n")}\n${REPORT}\n`);
const via = (at, extra = {}) => ({ task: `Read and follow ${at}`, role: "implementation", ...extra });

test("refuses a speed or defect brief missing Step 0 or Equal output, naming the brief", () => {
  for (const kind of ["speed", "defect", "Defect", "SPEED"]) {
    const both = refuses(via(briefOf(`${kind}-none.md`, `Kind: ${kind}`)), STEP_ASK, EQUAL_ASK, `${kind}-none.md`);
    expect(both).toContain(`Kind: ${kind.toLowerCase()}`);
    for (const [missing, present] of [[STEP_ASK, EQUAL], [EQUAL_ASK, STEP]]) {
      for (const bad of ["", "   ", "<what you measure>", "TBD", "todo", "...", "**TBD**"]) {
        const label = missing.startsWith("Step") ? "Step 0:" : "Equal output:";
        const at = briefOf(`${kind}-${label[0]}-${bad.trim().length}-${bad.charCodeAt(0) || 0}.md`, `Kind: ${kind}`, present, `${label} ${bad}`);
        const reason = refuses(via(at), missing, at);
        expect(reason).not.toContain(missing === STEP_ASK ? EQUAL_ASK : STEP_ASK);
      }
    }
  }
});

test("allows a speed or defect brief with both lines, and other", () => {
  for (const kind of ["speed", "defect"]) allows(via(briefOf(`${kind}-ok.md`, `Kind: ${kind}`, STEP, EQUAL)));
  allows(via(briefOf("other.md", "Kind: other")));
  allows(via(briefOf("decorated.md", "- **Kind:** speed", "* **Step 0**: profile it.", "1. __Equal output:__ same bytes.")));
  allows(via(briefOf("crlf.md", "Kind: speed\r", `${STEP}\r`, `${EQUAL}\r`)));
  // The task and the brief count together.
  const split = briefOf("split.md", "Kind: defect", STEP);
  allows({ ...via(split), task: `${EQUAL}\nRead and follow ${split}` });
  refuses(via(split), EQUAL_ASK); // the same brief alone
});

test("the stricter of two kinds counts, and an unknown kind is no kind", () => {
  refuses(via(briefOf("two-kinds.md", "Kind: other", "Kind: speed")), STEP_ASK);
  refuses(via(briefOf("two-kinds-b.md", "Kind: defect", "Kind: other")), STEP_ASK);
  expect(notes(via(briefOf("unknown-kind.md", "Kind: chore")))).toContain(NO_KIND);
});

test("an implementation brief with no Kind line gets a note, never a refusal", () => {
  const note = notes(via(BRIEF));
  expect(note).toContain(NO_KIND);
  expect(note).not.toContain("\n");
  allows(via(BRIEF, { role: undefined }));
  // Words such as slow or fix never stand in for the kind.
  expect(notes(via(briefOf("slow.md", "The build is slow; fix it.")))).toContain(NO_KIND);
});

test("only a labelled line outside a code fence counts", () => {
  const fenced = briefOf("fenced.md", "```", "Kind: speed", "```");
  expect(notes(via(fenced))).toContain(NO_KIND);
  expect(notes(via(briefOf("tilde.md", "~~~md", "Kind: defect", "~~~")))).toContain(NO_KIND);
  refuses(via(briefOf("after-fence.md", "```", "x", "```", "Kind: speed")), STEP_ASK);
  // Prose that merely contains "kind:" is not the label.
  expect(notes(via(briefOf("prose.md", "This kind: speed is not a label.", "Some kind: defect.")))).toContain(NO_KIND);
});

test("a review is never asked, whatever the kind", () => {
  allows(via(briefOf("review-speed.md", "Kind: speed"), { role: "review" }));
  allows(via(BRIEF, { role: "review" }));
});

test("with no brief, or one this Mac can't read, the task alone decides", () => {
  // no brief named
  refuses({ task: `Kind: speed\n${REPORT}`, role: "implementation" }, "the task says Kind: speed", STEP_ASK);
  allows({ task: `Kind: speed\n${STEP}\n${EQUAL}\n${REPORT}`, role: "implementation" });
  expect(notes({ task: REPORT, role: "implementation" })).toContain(NO_KIND);
  // the other Mac: the task's own kind is judged, and no note is claimed
  const other = { target: { ...CLAUDE, environmentId: "other-mac" }, role: "implementation" };
  refuses({ ...other, task: `Read and follow ${GONE}\nKind: defect\n${STEP}` }, EQUAL_ASK, "put them in the task");
  allows({ ...other, task: `Read and follow ${GONE}\nKind: defect\n${STEP}\n${EQUAL}` });
  allows({ ...other, task: `Read and follow ${GONE}` });
  // too large, or not permitted
  const big = file("big.md", `Kind: speed\n${"x".repeat(300 * 1024)}`);
  allows(via(big));
  refuses({ ...via(big), task: `Read and follow ${big}\nKind: speed` }, STEP_ASK, "the task");
  const locked = path.join(dir, "locked-kind");
  mkdirSync(locked);
  writeFileSync(path.join(locked, "b.md"), "Kind: speed\n");
  chmodSync(locked, 0o000);
  try {
    allows(via(`${locked}/b.md`, { task: `Read and follow ${locked}/b.md. ${REPORT}` }));
  } finally {
    chmodSync(locked, 0o700);
  }
});

test("the kind rule never hides an older refusal", () => {
  const reason = refuses({ ...via(briefOf("with-tier.md", "Kind: speed")), target: codex({}) }, USE_DEFAULT, STEP_ASK);
  expect(reason.match(/DISPATCH-CHECK/g)).toHaveLength(1);
  refuses({ task: `Read and follow ${GONE}. Kind: speed`, role: "implementation" }, GONE);
});

test("a long run of spaces in a field is read in linear time and keeps an older refusal", () => {
  const fast = { target: { ...CLAUDE, options: { effort: "medium", fastMode: true } } };
  const field = (spaces) => `Kind: defect\nStep 0: baseline${" ".repeat(spaces)}test\n${EQUAL}\n`;
  const pad = (text) => text + "Some text.\n".repeat(Math.floor((250 * 1024 - text.length) / 11));
  const short = briefOf("spaces-short.md", pad(field(1)));
  const long = briefOf("spaces-long.md", pad(field(200_000)));
  const timed = (input) => {
    const started = performance.now();
    const reason = refuses({ ...fast, ...input }, "fastMode");
    return [performance.now() - started, reason];
  };
  timed(via(short)); // warm up
  const [base] = timed(via(short));
  const [took, reason] = timed(via(long));
  expect(reason).not.toContain(STEP_ASK);
  expect(took - base).toBeLessThan(100);
  // the same field in the task
  const [inTask] = timed({ role: "implementation", task: `${field(200_000)}${REPORT}` });
  expect(inTask - base).toBeLessThan(100);
});

test("the whole kind value decides", () => {
  for (const value of ["speed-sample", "defect.created", "speed of delivery", "speed | kph", "speedy", "other things"]) {
    expect(notes({ task: `Kind: ${value}\n${REPORT}`, role: "implementation" })).toContain(NO_KIND);
  }
  for (const value of ["__defect__", "**speed**", "`speed`", "speed.", "**Defect**.", "  speed  "]) {
    refuses({ task: `Kind: ${value}\n${REPORT}`, role: "implementation" }, STEP_ASK);
  }
  // a byte-order mark before the first line, and a lone CR as a line end
  refuses(via(file("bom.md", `\uFEFFKind: speed\n${REPORT}\n`)), STEP_ASK);
  refuses({ task: `Kind: speed\r${REPORT}`, role: "implementation" }, STEP_ASK);
  allows({ task: `Kind: speed\r${STEP}\r${EQUAL}\r${REPORT}`, role: "implementation" });
});

test("a fence closes only on the same mark, as long or longer, with nothing after it", () => {
  const task = (...lines) => ({ task: `${lines.join("\n")}\n${REPORT}`, role: "implementation" });
  expect(notes(task("~~~md", "~~~js", "Kind: speed", "~~~", "~~~"))).toContain(NO_KIND);
  refuses(task("Kind: defect", "~~~md", "~~~js", "Step 0: example", "Equal output: example", "~~~", "~~~"), STEP_ASK, EQUAL_ASK);
  expect(notes(task("- ~~~text", "  Kind: speed", "  ~~~"))).toContain(NO_KIND);
  expect(notes(task("1. ```js", "   Kind: speed", "   ```"))).toContain(NO_KIND);
  expect(notes(task("````", "```", "Kind: speed", "````"))).toContain(NO_KIND); // shorter does not close
  expect(notes(task("```", "~~~", "Kind: speed", "```"))).toContain(NO_KIND); // other mark does not close
  refuses(task("~~~", "x", "~~~~", "Kind: speed"), STEP_ASK); // longer closes
  refuses(task("```", "x", "```   ", "Kind: speed"), STEP_ASK); // trailing spaces close
  refuses(task("- ~~~text", "  x", "  ~~~", "Kind: speed"), STEP_ASK);
  refuses(task("``` a`b", "Kind: speed"), STEP_ASK); // a backtick in the info string: not a fence
});

test("an indented fence mark, and a fence inside a list, are read as Markdown reads them", () => {
  const task = (...lines) => ({ task: `${lines.join("\n")}\n${REPORT}`, role: "implementation" });
  // Four columns, or a tab, before the mark: it is text inside the fence, not its end.
  for (const inner of ["    ~~~", "\t~~~", "  \t~~~"]) {
    refuses(task("Kind: speed", "~~~md", inner, STEP, EQUAL, "~~~"), STEP_ASK, EQUAL_ASK);
    expect(notes(task("~~~", inner, "Kind: speed", "~~~"))).toContain(NO_KIND);
    refuses(task(inner, "Kind: speed"), STEP_ASK); // and it opens none
  }
  refuses(task("   ~~~", "x", "   ~~~", "Kind: speed"), STEP_ASK); // three columns still do
  // A list inside a list, and a list fence that ends with its item.
  for (const mark of ["- - ", "1. - ", "- "]) {
    expect(notes(task(`${mark}~~~md`, "    Kind: speed", "    ~~~"))).toContain(NO_KIND);
    refuses(task("Kind: defect", "", `${mark}~~~md`, `    ${STEP}`, `    ${EQUAL}`, "    ~~~"), STEP_ASK, EQUAL_ASK);
    refuses(task(`${mark}~~~md`, "  example", "", "Kind: speed"), STEP_ASK);
    refuses(task(`${mark}text`, "", "  ~~~", "  example", "", "Kind: speed"), STEP_ASK);
  }
  // After the list, an indented fence is a fence of its own again.
  expect(notes(task("- text", "", "Plain text.", "", "  ~~~", "Kind: speed", "  ~~~"))).toContain(NO_KIND);
});

test("a label counts only at the start of its line, and the refusal says so", () => {
  const task = (...lines) => ({ task: `${lines.join("\n")}\n${REPORT}`, role: "implementation" });
  expect(notes(task("  Kind: speed"))).toContain(NO_KIND);
  refuses(task("Kind: speed", `  ${STEP}`, EQUAL), STEP_ASK, "at the start of a line");
  refuses(task("Kind: speed", `  ${STEP}`, `  ${EQUAL}`), "these lines, each at the start of a line,");
  allows(task("- Kind: speed", `- ${STEP}`, `- ${EQUAL}`));
});

test("a task that follows plain words, not a file, gets the note; an unclear name stays quiet", () => {
  const says = (text) => notes({ task: `${text}\n${REPORT}`, role: "implementation" });
  for (const prose of ["Read and follow the checklist.", "Read and follow the checklist. Then build it.", "Read and follow the steps below\n"]) {
    expect(says(prose)).toContain(NO_KIND);
  }
  for (const unclear of [
    `Read and follow the brief ${GONE}, then build.`,
    "Read and follow the plan in\n/plans/a.md first.",
    "Read and follow brief.md.",
    "Read and follow `brief`.",
    `Read and follow the checklist. Read and follow ${GONE}, too.`,
  ]) {
    expect(says(unclear)).not.toContain(NO_KIND);
  }
});

test("real text in a field has a letter or digit in any script", () => {
  for (const bad of ["-", "—", "--", "*", "?!"]) {
    refuses({ task: `Kind: speed\nStep 0: ${bad}\nEqual output: ${bad}\n${REPORT}`, role: "implementation" }, STEP_ASK, EQUAL_ASK);
  }
  allows({ task: `Kind: speed\nStep 0: מדידה של כל שלב\nEqual output: 1\n${REPORT}`, role: "implementation" });
});
