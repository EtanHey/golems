#!/usr/bin/env bun
/**
 * One-time script to re-authorize Google OAuth with both Gmail + Calendar scopes.
 * Opens browser → user clicks Allow → prints new refresh token.
 *
 * Usage: bun scripts/reauth-google.ts
 */

import { randomBytes, timingSafeEqual } from "node:crypto";

const SCOPES = [
  "https://www.googleapis.com/auth/gmail.readonly",
  "https://www.googleapis.com/auth/gmail.send",
  "https://www.googleapis.com/auth/calendar",
  "https://www.googleapis.com/auth/calendar.events",
];

const REDIRECT_URI = "http://localhost:9876";

type CallbackResult = {
  response: Response;
  exit?: { code: 0 | 1; delay: number };
};

export async function handleCallback(
  url: URL,
  expectedState: string,
  exchange: (code: string) => Promise<void>,
): Promise<CallbackResult> {
  const state = url.searchParams.get("state");
  const received = Buffer.from(state ?? "");
  const expected = Buffer.from(expectedState);
  if (!state || received.length !== expected.length || !timingSafeEqual(received, expected)) {
    return { response: new Response("Invalid OAuth state.", { status: 400 }) };
  }

  const code = url.searchParams.get("code");
  const error = url.searchParams.get("error");
  if (error) {
    console.error("\n❌ Auth error:", error);
    return {
      response: new Response(`Auth error: ${error}`, { status: 400 }),
      exit: { code: 1, delay: 100 },
    };
  }
  if (!code) {
    return { response: new Response("Waiting for OAuth callback...", { status: 200 }) };
  }

  try {
    await exchange(code);
    return {
      response: new Response(
        "<h1>Success!</h1><p>Got refresh token. You can close this tab.</p>",
        { headers: { "Content-Type": "text/html" } },
      ),
      exit: { code: 0, delay: 500 },
    };
  } catch (err) {
    console.error("\n❌ Token exchange failed:", err);
    return {
      response: new Response(`Token exchange failed: ${err}`, { status: 500 }),
      exit: { code: 1, delay: 100 },
    };
  }
}

if (import.meta.main) {
  await import("@golems/shared/lib/load-env");
  const { google } = await import("googleapis");

  const clientId = process.env.GMAIL_CLIENT_ID;
  const clientSecret = process.env.GMAIL_CLIENT_SECRET;

  if (!clientId || !clientSecret) {
    console.error("Missing GMAIL_CLIENT_ID or GMAIL_CLIENT_SECRET in .env");
    process.exit(1);
  }

  const oauth2Client = new google.auth.OAuth2(
    clientId,
    clientSecret,
    REDIRECT_URI,
  );

  const state = randomBytes(32).toString("hex");

  const authUrl = oauth2Client.generateAuthUrl({
    access_type: "offline",
    prompt: "consent", // Force re-consent to get new refresh token
    scope: SCOPES,
    state,
  });

  console.log("\n🔑 Opening browser for Google OAuth...\n");
  console.log("If it doesn't open, visit:\n", authUrl, "\n");

  // Open in Brave
  Bun.spawn(["open", "-a", "Brave Browser", authUrl]);

  // Start local server to catch the callback
  const server = Bun.serve({
    hostname: "127.0.0.1",
    port: 9876,
    async fetch(req) {
      const result = await handleCallback(new URL(req.url), state, async (code) => {
        const { tokens } = await oauth2Client.getToken(code);
        console.log("\n✅ Got tokens!");
        console.log("\nGMAIL_REFRESH_TOKEN=" + tokens.refresh_token);
        console.log("\nScopes:", tokens.scope);
        console.log(
          "\nUpdate your .env file and 1Password with the new GMAIL_REFRESH_TOKEN above.",
        );
      });
      if (result.exit) {
        const { code, delay } = result.exit;
        setTimeout(() => process.exit(code), delay);
      }
      return result.response;
    },
  });

  console.log(`Listening on http://localhost:${server.port} for callback...`);
}
