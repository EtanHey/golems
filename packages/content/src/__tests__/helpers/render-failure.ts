import { mock } from "bun:test";
import { handleRequest } from "../../http-service";

// Keep module mocks in this child. Exercise the real job and HTTP handlers.
mock.module("@remotion/bundler", () => ({ bundle: async () => "fixture" }));
mock.module("@remotion/renderer", () => ({
  selectComposition: async () => { throw new Error("Missing composition"); },
  renderMedia: mock(),
  renderStill: mock(),
}));

for (const route of ["render", "still"]) {
  const response = await handleRequest(new Request(`http://localhost/api/remotion/${route}`, {
    method: "POST",
    body: JSON.stringify({ compositionId: "Missing", outputPath: "unused" }),
  }));
  console.log(JSON.stringify({ route, code: response.status, job: await response.json() }));
}
