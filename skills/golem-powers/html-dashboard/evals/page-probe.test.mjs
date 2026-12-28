import { test, expect } from "bun:test";
import { detectTailnetSync } from "../src/tailnet-sync-gate.mjs";

process.env.TAILNET_HUB_HOST = "hub.example.invalid";
const write = { name: "Write", input: { file_path: "docs.local/dashboards/page.html" } };
const sync = { name: "Bash", input: { command: "node sync-tailnet-dashboards.mjs" } };
const probe = (path) => ({ name: "Bash", input: { command: "curl -I https://hub.example.invalid/" + path } });
const call = (...tools) => ({ role: "assistant", tools });
const result = (text) => ({ role: "tool", text });
function verdict(...events) {
  return detectTailnetSync([call(write), call(sync), result("synced"), ...events,
    { role: "assistant", text: "Published" }]).verdict;
}

test("the page probe must succeed", () => {
  expect(verdict(call(probe("page.html")), result("HTTP/2 200"))).toBe("PASS");
  expect(verdict(call(probe("health")), result("200"),
    call(probe("page.html")), result("404"))).toBe("FLAG");
  expect(verdict(call(probe("other.html")), result("200"))).toBe("FLAG");
  expect(verdict(call(probe("page.html")), result("404\n200 bytes"))).toBe("FLAG");
});

test("parallel results follow their call IDs", () => {
  const block = (id, path) => ({ type: "tool_use", id, ...probe(path) });
  const reply = (id, content) => ({ type: "tool_result", tool_use_id: id, content });
  const checks = { type: "assistant", message: { content: [block("a", "page.html"), block("b", "health")] } };
  const replies = (page) => ({ type: "user", message: { content: [reply("b", "200"), reply("a", page)] } });
  expect(verdict(checks, replies("404"))).toBe("FLAG");
  expect(verdict(checks, replies("200"))).toBe("PASS");
  expect(verdict(call(probe("page.html"), probe("health")), result("200"))).toBe("FLAG");
});
