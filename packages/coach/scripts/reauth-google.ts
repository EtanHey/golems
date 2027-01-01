#!/usr/bin/env bun
/**
 * One-time script to re-authorize Google OAuth with both Gmail + Calendar scopes.
 * Opens browser → user clicks Allow → prints new refresh token.
 *
 * Usage: bun scripts/reauth-google.ts
 */

import { randomBytes, timingSafeEqual } from "node:crypto";
import { networkInterfaces } from "node:os";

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
  claim: () => boolean = () => true,
): Promise<CallbackResult> {
  const state = url.searchParams.get("state");
  const received = Buffer.from(state ?? "");
  const expected = Buffer.from(expectedState);
  if (!state || received.length !== expected.length || !timingSafeEqual(received, expected)) {
    return { response: new Response("Invalid OAuth state.", { status: 400 }) };
  }

  const code = url.searchParams.get("code");
  const error = url.searchParams.get("error");
  if ((code || error) && !claim()) {
    return { response: new Response("Callback already received.", { status: 409 }) };
  }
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

function ipv6LoopbackMissing() {
  try {
    const addresses = Object.values(networkInterfaces()).flat();
    return addresses.some((a) => a?.address === "127.0.0.1") &&
      !addresses.some((a) => a?.address === "::1");
  } catch {
    // An unreadable interface list cannot establish that IPv6 is absent.
    return false;
  }
}

export function startCallback(
  port: number,
  state: string,
  exchange: (code: string) => Promise<void>,
  timeoutMs = 5 * 60_000,
) {
  const done = Promise.withResolvers<0 | 1>();
  let claimed = false;
  function claim() {
    if (claimed) return false;
    claimed = true;
    return true;
  }

  async function fetch(req: Request) {
    const result = await handleCallback(new URL(req.url), state, exchange, claim);
    if (result.exit && !stopping) {
      const { code, delay } = result.exit;
      clearTimeout(timer);
      timer = setTimeout(() => stop(code), delay);
    }
    return result.response;
  }

  function bind(hostname: string) {
    try {
      return Bun.serve({ hostname, port, fetch });
    } catch (cause) {
      throw new Error(`Cannot listen on ${hostname} port ${port}`, { cause });
    }
  }

  const servers = [bind("127.0.0.1")];
  port = servers[0].port!;
  try {
    servers.push(bind("::1"));
  } catch (error) {
    if (!ipv6LoopbackMissing()) {
      void servers[0].stop(true);
      throw error;
    }
    console.warn("No IPv6 loopback (::1). Using 127.0.0.1 only.");
  }

  let stopping = false;
  let timer = setTimeout(() => {
    console.error("Google sign-in timed out.");
    void stop(1);
  }, timeoutMs);

  async function stop(code: 0 | 1 = 1) {
    if (stopping) return done.promise;
    stopping = true;
    clearTimeout(timer);
    await Promise.all(servers.map((server) => server.stop(true)));
    done.resolve(code);
    return code;
  }

  return { port, done: done.promise, stop };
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

  const listener = startCallback(9876, state, async (code) => {
    const { tokens } = await oauth2Client.getToken(code);
    console.log("\n✅ Got tokens!");
    console.log("\nGMAIL_REFRESH_TOKEN=" + tokens.refresh_token);
    console.log("\nScopes:", tokens.scope);
    console.log(
      "\nUpdate your .env file and 1Password with the new GMAIL_REFRESH_TOKEN above.",
    );
  });

  try {
    console.log(`Listening on ${REDIRECT_URI} for callback...`);
    console.log("\n🔑 Opening browser for Google OAuth...\n");
    console.log("If it doesn't open, visit:\n", authUrl, "\n");
    Bun.spawn(["open", "-a", "Brave Browser", authUrl]);
    process.exit(await listener.done);
  } finally {
    await listener.stop();
  }
}
