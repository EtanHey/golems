import { expect, test } from "bun:test";
import { buildReplyDraft, type ReplyDraftInput } from "../../email/draft-reply";

function reply(intent: ReplyDraftInput["intent"], category = "other") {
  return buildReplyDraft({
    originalSubject: "Invitation",
    originalFrom: "events@example.invalid",
    originalSnippet: "",
    category,
    intent,
  }).body;
}

test("generic replies respect the requested intent", () => {
  expect(reply("decline")).toContain("decline");
  expect(reply("accept")).toContain("accept");
  expect(reply("interested")).toContain("interested");
  expect(reply("followup")).toContain("Following up");
  expect(reply("acknowledge")).toContain("received");
});

test("partial categories fall back by intent and keep specific replies", () => {
  expect(reply("decline", "urgent")).toBe(reply("decline"));
  expect(reply("accept", "job")).toBe(reply("accept"));
  expect(reply("interested", "interview")).toBe(reply("interested"));
  expect(reply("accept", "interview")).toContain("interview");
});
