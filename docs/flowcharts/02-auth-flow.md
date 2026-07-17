# 02 · Auth & session

Three ways in — email/password, provider OAuth (Google/Microsoft), and native
id-token exchange (Google/Apple mobile) — all resolve to the **same app session
JWT**, delivered as an httpOnly cookie (web) or a Bearer token (mobile). Code:
`backend/app/auth/`.

## Sign-in options → one session

```mermaid
flowchart TD
    start(["User wants in"]) --> choice{"Method?"}

    choice -->|"Email/password"| pw["POST /api/auth/register or /login<br/>Argon2id · HIBP breach check · lockout"]
    choice -->|"Google (web)"| gweb["GET /api/auth/login/google<br/>→ consent URL (PKCE S256)"]
    choice -->|"Microsoft (web)"| msweb["GET /api/auth/signin/microsoft<br/>→ consent URL (PKCE S256)"]
    choice -->|"Google (native)"| gmob["POST /api/auth/google/mobile<br/>verify id_token"]
    choice -->|"Apple (native)"| amob["POST /api/auth/apple/mobile<br/>verify vs Apple JWKS"]

    gweb --> cb["GET /api/&lt;provider&gt;/oauth/callback<br/>validate state · exchange code (server-side)"]
    msweb --> cb

    pw --> sess
    gmob --> sess
    amob --> sess
    cb --> sess

    sess["issue_session_token(user)<br/>app/auth/session.py"] --> deliver{"Client type"}
    deliver -->|"web"| cookie["Set httpOnly session cookie<br/>domain auto-scoped to shared parent"]
    deliver -->|"mobile"| bearer["Return {token, user}<br/>used as Authorization: Bearer"]

    cookie --> me
    bearer --> me
    me["GET /api/auth/me hydrates the user<br/>every protected route uses @login_required"] --> done(["Authenticated"])
```

## OAuth callback (Google/Microsoft), in detail

```mermaid
sequenceDiagram
    participant B as Browser
    participant API as Flask API
    participant P as Provider (Google/MS)
    B->>API: GET /api/auth/login/google?return_to=…
    API->>API: derive redirect_uri from Host (allow-listed)<br/>build PKCE + encrypted state
    API-->>B: { authorization_url }
    B->>P: open consent screen
    P-->>B: redirect to /api/&lt;provider&gt;/oauth/callback?code&state
    B->>API: callback
    API->>API: read/verify state (Fernet, TTL) · reject forgery
    API->>P: exchange code (client_secret stays server-side)
    P-->>API: tokens (refresh token encrypted at rest)
    API-->>B: set session cookie · redirect to return_to
```

## Notes

- **Provider-independent bounce bug (prod):** OAuth succeeds but `/api/auth/me`
  fails when the edge proxy doesn't forward it, or `redirect_uri` falls back to a
  stale `localhost` — both are deploy/config issues, not code. See
  [`../EDGE_PROXY.md`](../EDGE_PROXY.md).
- **Apple/Microsoft** are code-complete but need real credentials
  (`APPLE_CLIENT_ID`, `MICROSOFT_OAUTH_*`); until set they return `503 …_not_configured`.
- **Sign-in ≠ connect:** signing in with Microsoft grants identity only.
  Calendar/mail/etc. require a separate **connect** step (Dashboard → connections).
