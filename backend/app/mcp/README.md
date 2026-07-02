# Google Automation Hub — MCP Server (optional)

This MCP server is an **optional external interface** over the same internal tool
registry and policy engine used by the web app. It does not replace the REST API;
it sits above it.

## Guarantees

- **Feature-flagged.** Runs only when `GOOGLE_MCP_ENABLED=true`.
- **Same policy engine.** Tools call the shared `tool_registry` + `execution_policy`,
  so scope checks, ownership, and confirmation rules are identical to the web app.
- **No raw tokens from clients.** The client never sends Google access/refresh
  tokens. The user is identified by a short **app session JWT** in
  `GAH_SESSION_TOKEN`, verified with `APP_JWT_SECRET`.
- **Single-user isolation.** A running server only ever acts as the one user in
  that token. It cannot reach any other user's account.
- **Strict schemas.** Every tool has a JSON input schema. Write tools are split:
  - `<connector>_prepare_<action>` — preview only, makes no changes.
  - `<connector>_<action>_approved` — executes, and **requires `confirm: true`**.
- Read tools (e.g. `gmail_search_messages`, `contacts_search_contacts`,
  `calendar_list_events`, `calendar_find_free_time`, `maps_search_places`,
  `maps_get_directions`) execute immediately.

## Resources

- `gah://connection-status` — which Google services the user connected.
- `gah://capabilities` — all tools and their read/write mode.
- `gah://approval-policy` — how write actions are gated.

## Get a session token for local testing

1. Run the backend and sign in via the web app (`Continue with Google`).
2. Copy the `gah_session` cookie value from your browser dev tools, **or** mint one
   in a shell:
   ```bash
   cd backend
   python -c "from app import create_app; from app.auth.session import issue_session_token; from app.models import User; \
   app=create_app(); ctx=app.app_context(); ctx.push(); u=User.query.first(); print(issue_session_token(u))"
   ```

## Run it

```bash
cd backend
GOOGLE_MCP_ENABLED=true GAH_SESSION_TOKEN="<jwt>" python -m app.mcp.server
```

It speaks MCP over stdio. Point any MCP client at that command. Example client
entry (Claude Desktop / generic MCP config):

```json
{
  "mcpServers": {
    "google-automation-hub": {
      "command": "python",
      "args": ["-m", "app.mcp.server"],
      "cwd": "/absolute/path/to/backend",
      "env": {
        "GOOGLE_MCP_ENABLED": "true",
        "GAH_SESSION_TOKEN": "<jwt>",
        "MONGODB_URI": "mongodb://localhost:27017/automation_hub",
        "GOOGLE_OAUTH_CLIENT_ID": "...",
        "GOOGLE_OAUTH_CLIENT_SECRET": "...",
        "GOOGLE_TOKEN_ENCRYPTION_KEY": "...",
        "APP_JWT_SECRET": "..."
      }
    }
  }
}
```

## Quick manual check (without a full client)

```bash
cd backend
GOOGLE_MCP_ENABLED=true GAH_SESSION_TOKEN="<jwt>" \
python -c "from app.mcp.server import _all_tool_specs; import json; print(json.dumps([t['name'] for t in _all_tool_specs()], indent=2))"
```

This prints every exposed MCP tool name, confirming the registry wired up.
