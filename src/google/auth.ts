import { promises as fs } from "node:fs";
import path from "node:path";
import { google } from "googleapis";
import { AppConfig, loadConfig, requireGoogleOAuthConfig } from "../config.js";

export const GOOGLE_CALENDAR_SCOPES = ["https://www.googleapis.com/auth/calendar"];

export function createOAuthClient(config: AppConfig = loadConfig()) {
  const oauth = requireGoogleOAuthConfig(config);
  return new google.auth.OAuth2(oauth.clientId, oauth.clientSecret, oauth.redirectUri);
}

export async function saveTokenFile(tokenPath: string, credentials: unknown) {
  await fs.mkdir(path.dirname(tokenPath), { recursive: true });
  await fs.writeFile(tokenPath, JSON.stringify(credentials, null, 2), "utf8");
}

export async function getAuthenticatedOAuthClient(config: AppConfig = loadConfig()) {
  const oauth2Client = createOAuthClient(config);

  let tokenText: string;
  try {
    tokenText = await fs.readFile(config.google.tokenPath, "utf8");
  } catch {
    throw new Error(
      `Google token was not found at ${config.google.tokenPath}. Run npm run oauth first, then restart your MCP client.`
    );
  }

  oauth2Client.setCredentials(JSON.parse(tokenText));
  return oauth2Client;
}
