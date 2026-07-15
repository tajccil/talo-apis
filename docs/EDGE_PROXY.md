# Edge reverse proxy: forward the WHOLE `/api/` surface to the backend

## Symptom

OAuth (Google **and** Microsoft) completes, the browser lands on
`/dashboard?signed_in=1`, the SPA calls `GET /api/auth/me`, gets **401**, and
bounces back to the login page. Both providers fail identically.

## Root cause

The edge reverse proxy in front of the SPA host (in the current deployment,
**Apache/2.4.66 on `talo.cortexcraft.com`**) only forwards a *hand-picked subset*
of `/api/` paths to the backend. The OAuth entry/callback paths are proxied, but
the post-login endpoints are **not** — Apache answers them itself with its own
HTML 401/404/405, so the request never reaches Flask.

Proven against production (`curl -sD -`):

| Path on `talo.cortexcraft.com` | Status | `Server` | Reaches backend? |
|---|---|---|---|
| `/api/health` | 200 | `nginx/1.31.1` | ✅ |
| `/api/openapi.json` | 200 | `nginx/1.31.1` | ✅ |
| `/api/auth/login/google` | 200 | `nginx/1.31.1` | ✅ |
| `/api/auth/signin/microsoft` | 200 | `nginx/1.31.1` | ✅ |
| `/api/google/oauth/callback` | 302 | `nginx/1.31.1` | ✅ |
| `/api/microsoft/oauth/callback` | 302 | `nginx/1.31.1` | ✅ |
| **`/api/auth/me`** | **401** | **`Apache/2.4.66`** | ❌ |
| **`/api/auth/logout`** | **405** | **`Apache/2.4.66`** | ❌ |
| **`/api/connections`** | **401** | **`Apache/2.4.66`** | ❌ |
| **`/api/chat/conversations`** | **401** | **`Apache/2.4.66`** | ❌ |
| **`/api/brief`** | **404** | **`Apache/2.4.66`** | ❌ |
| **`/api/auth/register`** | **405** | **`Apache/2.4.66`** | ❌ |

The backend itself is healthy and correct — the very same endpoint on the API
host returns proper JSON:

```
$ curl -s https://apis.talo.cortexcraft.com/api/auth/me
{"error":"unauthorized","message":"Sign in required."}   # Server: gunicorn
```

So this is **not** a backend/session/cookie bug. It is purely that
`GET /api/auth/me` on the SPA host is intercepted by Apache instead of being
proxied to the backend. The SPA authenticates with the httpOnly session cookie,
but the request that would present it never arrives at Flask.

The Apache 401 body is the giveaway — it is Apache's `mod_auth` challenge, not
the app's JSON:

```
401 UNAUTHORIZED
This server could not verify that you are authorized to access the document
requested. ...
```

## Fix

The edge proxy must forward **every** `/api/` request to the backend with a
single catch-all rule, and must not apply its own HTTP auth to `/api/`. Do not
maintain a per-path allowlist — new endpoints will always be missed.

### Apache (the current `talo.cortexcraft.com` front)

```apache
<VirtualHost *:443>
    ServerName talo.cortexcraft.com
    # ... existing TLS config ...

    ProxyPreserveHost On
    ProxyRequests Off

    # Forward the ENTIRE API surface to the backend. One rule, no allowlist.
    # Point this at wherever the backend is reachable from the edge host, e.g.
    # the API subdomain or the in-network nginx/gunicorn upstream.
    ProxyPass         /api/  https://apis.talo.cortexcraft.com/api/
    ProxyPassReverse  /api/  https://apis.talo.cortexcraft.com/api/

    # The app authenticates via its own session cookie — never gate /api/ with
    # Apache Basic/Digest auth, or you get exactly the 401 above.
    <Location "/api/">
        Require all granted
        # Remove any AuthType / AuthName / Require valid-user here.
    </Location>

    # SPA fallback for everything else.
    DocumentRoot /var/www/talo
    <Directory /var/www/talo>
        Require all granted
        FallbackResource /index.html
    </Directory>
</VirtualHost>
```

Delete any narrow `ProxyPass /api/auth/login/... ` / `ProxyPass /api/health ...`
lines — the single `ProxyPass /api/` above replaces them.

### nginx (the reference config this repo ships)

`frontend/nginx.conf` already does this correctly and needs no change:

```nginx
location /api/ {
    proxy_pass http://backend:5000;   # forwards ALL of /api/, not a subset
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    # ...
}
```

## Verify after applying

```bash
# All must show Server: gunicorn/nginx (backend), never Apache:
for p in /api/health /api/auth/me /api/auth/logout /api/connections; do
  curl -s -D - -o /dev/null "https://talo.cortexcraft.com$p" | grep -i '^server:'
done
```

Then in the browser: sign in with Google **or** Microsoft → `/dashboard?signed_in=1`
→ `GET /api/auth/me` returns **200** with the user → dashboard stays.

> Note: the backend also auto-scopes the session cookie to the shared parent
> domain (`talo.cortexcraft.com`) so it is valid whether `/api/auth/me` is served
> same-origin (via the edge proxy) or directly on `apis.` — see
> `backend/app/auth/session.py`.
