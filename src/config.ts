import "dotenv/config";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";

interface OAuthFileClient {
  client_id?: string;
  client_secret?: string;
  redirect_uris?: string[];
}

interface OAuthCredentialsFile {
  installed?: OAuthFileClient;
  web?: OAuthFileClient;
}

export interface AppConfig {
  google: {
    oauthCredentialsPath?: string;
    clientId?: string;
    clientSecret?: string;
    redirectUri: string;
    tokenPath: string;
    defaultCalendarId: string;
  };
  defaults: {
    timezone: string;
    restaurantCity?: string;
    restaurantPartySize: number;
  };
  automation: {
    mode: "dry-run" | "webhook";
    webhookUrl?: string;
    webhookToken?: string;
  };
}

function resolveFromProject(value: string): string {
  return path.isAbsolute(value) ? value : path.resolve(process.cwd(), value);
}

function readOAuthCredentials(filePath?: string): OAuthFileClient | undefined {
  if (!filePath) {
    return undefined;
  }

  const resolvedPath = resolveFromProject(filePath);
  if (!existsSync(resolvedPath)) {
    return undefined;
  }

  const parsed = JSON.parse(readFileSync(resolvedPath, "utf8")) as OAuthCredentialsFile;
  return parsed.installed ?? parsed.web;
}

function parseAutomationMode(value?: string): "dry-run" | "webhook" {
  return value === "webhook" ? "webhook" : "dry-run";
}

function defaultTimezone(): string {
  return process.env.DEFAULT_TIMEZONE ?? Intl.DateTimeFormat().resolvedOptions().timeZone ?? "UTC";
}

export function loadConfig(): AppConfig {
  const oauthCredentialsPath = process.env.GOOGLE_OAUTH_CREDENTIALS;
  const fileCredentials = readOAuthCredentials(oauthCredentialsPath);
  const redirectUri =
    process.env.GOOGLE_REDIRECT_URI ??
    fileCredentials?.redirect_uris?.[0] ??
    "http://localhost:4100/oauth2callback";

  return {
    google: {
      oauthCredentialsPath,
      clientId: process.env.GOOGLE_CLIENT_ID ?? fileCredentials?.client_id,
      clientSecret: process.env.GOOGLE_CLIENT_SECRET ?? fileCredentials?.client_secret,
      redirectUri,
      tokenPath: resolveFromProject(process.env.GOOGLE_TOKEN_PATH ?? "./data/google-token.json"),
      defaultCalendarId: process.env.GOOGLE_CALENDAR_ID ?? "primary"
    },
    defaults: {
      timezone: defaultTimezone(),
      restaurantCity: process.env.RESTAURANT_DEFAULT_CITY || undefined,
      restaurantPartySize: Number(process.env.RESTAURANT_DEFAULT_PARTY_SIZE ?? 2)
    },
    automation: {
      mode: parseAutomationMode(process.env.AUTOMATION_MODE),
      webhookUrl: process.env.AUTOMATION_WEBHOOK_URL || undefined,
      webhookToken: process.env.AUTOMATION_WEBHOOK_TOKEN || undefined
    }
  };
}

export function getSetupStatus(config = loadConfig()) {
  return {
    hasOAuthCredentials: Boolean(config.google.clientId && config.google.clientSecret),
    oauthCredentialsPath: config.google.oauthCredentialsPath,
    redirectUri: config.google.redirectUri,
    tokenPath: config.google.tokenPath,
    hasSavedToken: existsSync(config.google.tokenPath),
    defaultCalendarId: config.google.defaultCalendarId,
    timezone: config.defaults.timezone,
    automationMode: config.automation.mode,
    hasWebhookUrl: Boolean(config.automation.webhookUrl)
  };
}

export function requireGoogleOAuthConfig(config = loadConfig()) {
  if (!config.google.clientId || !config.google.clientSecret) {
    throw new Error(
      "Google OAuth credentials are missing. Set GOOGLE_OAUTH_CREDENTIALS to your downloaded credentials JSON, or set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET."
    );
  }

  return {
    clientId: config.google.clientId,
    clientSecret: config.google.clientSecret,
    redirectUri: config.google.redirectUri
  };
}
