#!/usr/bin/env tsx
import http from "node:http";
import { AddressInfo } from "node:net";
import { URL } from "node:url";
import { loadConfig } from "../src/config.js";
import { createOAuthClient, GOOGLE_CALENDAR_SCOPES, saveTokenFile } from "../src/google/auth.js";

async function main() {
  const config = loadConfig();
  const oauth2Client = createOAuthClient(config);
  const redirect = new URL(config.google.redirectUri);

  if (!["localhost", "127.0.0.1"].includes(redirect.hostname)) {
    throw new Error("This helper expects GOOGLE_REDIRECT_URI to use localhost, for example http://localhost:4100/oauth2callback.");
  }

  const server = http.createServer();
  const codePromise = new Promise<string>((resolve, reject) => {
    server.on("request", (request, response) => {
      const requestUrl = new URL(request.url ?? "/", config.google.redirectUri);

      if (requestUrl.pathname !== redirect.pathname) {
        response.writeHead(404);
        response.end("Not found");
        return;
      }

      const error = requestUrl.searchParams.get("error");
      if (error) {
        response.writeHead(400, { "content-type": "text/plain" });
        response.end(`Google returned an error: ${error}`);
        reject(new Error(error));
        return;
      }

      const code = requestUrl.searchParams.get("code");
      if (!code) {
        response.writeHead(400, { "content-type": "text/plain" });
        response.end("Missing code.");
        reject(new Error("Missing OAuth code."));
        return;
      }

      response.writeHead(200, { "content-type": "text/html" });
      response.end("<h1>Google Calendar connected</h1><p>You can close this tab and return to the terminal.</p>");
      resolve(code);
    });
  });

  await new Promise<void>((resolve) => {
    server.listen(Number(redirect.port || 4100), redirect.hostname, resolve);
  });

  const address = server.address() as AddressInfo;
  const authUrl = oauth2Client.generateAuthUrl({
    access_type: "offline",
    prompt: "consent",
    scope: GOOGLE_CALENDAR_SCOPES
  });

  console.log(`OAuth helper listening on http://${address.address}:${address.port}${redirect.pathname}`);
  console.log("\nOpen this URL in your browser, choose your Google account, and allow Calendar access:\n");
  console.log(authUrl);
  console.log("\nWaiting for Google to redirect back...");

  const code = await codePromise;
  const { tokens } = await oauth2Client.getToken(code);
  await saveTokenFile(config.google.tokenPath, tokens);

  console.log(`\nSaved Google token to ${config.google.tokenPath}`);
  server.close();
}

main().catch((error) => {
  console.error(error instanceof Error ? error.message : error);
  process.exit(1);
});
