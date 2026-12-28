import { mock } from "bun:test";
import { resetGmailClient } from "../../email/gmail-client";

const state: Record<string, unknown> = {
  lastEmailCheck: "2025-01-01T00:00:00Z",
  processedEmailIds: ["old", ...Array.from({ length: 499 }, (_, i) => "old-" + i)],
};
const scored: string[] = [];
const ids = Array.from({ length: 21 }, (_, i) => String(i));
const messages = {
  async list({ pageToken }: { pageToken?: string }) {
    const page = pageToken ? ["old", "19", ...ids.slice(20)] : ids.slice(0, 20);
    return { data: {
      messages: page.map((id) => ({ id })),
      nextPageToken: pageToken ? undefined : "more",
    } };
  },
  async get({ id }: { id: string }) {
    return { data: { id, internalDate: String(Date.parse("2025-01-01T01:00:00Z")), payload: {} } };
  },
};
resetGmailClient({ users: { messages } } as any);
mock.module("../../lib/state-store", () => ({
  getState: async (key: string) => state[key] ?? null,
  setState: async (key: string, value: unknown) => { state[key] = value; },
}));
mock.module("../../email/scorer", () => ({
  scoreEmail: async ({ id }: { id: string }) => {
    scored.push(id);
    return { score: 1, category: "unknown" };
  },
}));
mock.module("../../lib/event-log", () => ({ logEvent: async () => {} }));
const { processEmails } = await import("../../email/index");
// Skip the delay between synthetic scores.
globalThis.setTimeout = ((fn: () => void) => fn()) as unknown as typeof setTimeout;
await processEmails();
const first = scored.length;
await processEmails();
console.log("POLL=" + JSON.stringify({ first, scored, checkpoint: state.lastEmailCheck }));
