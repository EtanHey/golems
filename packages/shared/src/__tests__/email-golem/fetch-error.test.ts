import { expect, spyOn, test } from "bun:test";
import * as store from "../../lib/state-store";
import { resetGmailClient } from "../../email/gmail-client";
import { processEmails } from "../../email/index";

test("poll rejects list failures and accepts an empty inbox", async () => {
  const state = spyOn(store, "getState").mockImplementation(async (key) =>
    key === "lastEmailCheck" ? "2025-01-01T00:00:00Z" : [],
  );
  let offline = true;
  const list = async () => {
    if (offline) throw new Error("fixture offline");
    return { data: {} };
  };
  resetGmailClient({ users: { messages: { list } } } as any);
  try {
    await expect(processEmails()).rejects.toThrow("fixture offline");
    offline = false;
    await expect(processEmails()).resolves.toBeUndefined();
  } finally {
    state.mockRestore();
    resetGmailClient(null);
  }
});
