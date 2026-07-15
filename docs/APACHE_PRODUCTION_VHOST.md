# Production Apache VirtualHost for `talo.cortexcraft.com`

Hand this to the server administrator. It replaces the current Apache config,
whose partial `/api/` allowlist is why `GET /api/auth/me` returns Apache's own
401 instead of reaching the backend (see the last section for the full
explanation).

The app is a **same-origin SPA**: one host serves the built frontend *and*
forwards the entire `/api/` surface to the backend. This mirrors the repo's
canonical stack in `docker-compose.prod.yml` (Caddy → nginx serving the SPA +
proxying all `/api/` → gunicorn). Apache just has to play the Caddy+nginx role.

---

## 0. Prerequisites (once)

```bash
sudo a2enmod proxy proxy_http ssl headers rewrite
sudo systemctl restart apache2
```

Build and deploy the SPA static files (from this repo):

```bash
cd frontend
npm ci
npm run build            # outputs to frontend/dist/
sudo mkdir -p /var/www/talo
sudo cp -r dist/* /var/www/talo/
```

---

## 1. Complete VirtualHost

Save as `/etc/apache2/sites-available/talo.cortexcraft.com.conf`.
Keep your existing TLS certificate paths if they differ from the Let's Encrypt
defaults shown here.

```apache
# ---- HTTP: redirect everything to HTTPS ----
<VirtualHost *:80>
    ServerName talo.cortexcraft.com
    Redirect permanent / https://talo.cortexcraft.com/
</VirtualHost>

# ---- HTTPS: SPA + API ----
<VirtualHost *:443>
    ServerName talo.cortexcraft.com

    # --- TLS (adjust paths to your certificate) ---
    SSLEngine on
    SSLCertificateFile      /etc/letsencrypt/live/talo.cortexcraft.com/fullchain.pem
    SSLCertificateKeyFile   /etc/letsencrypt/live/talo.cortexcraft.com/privkey.pem

    # =====================================================================
    # API  — forward the ENTIRE /api/ surface to the backend. ONE rule.
    # Never maintain a per-path allowlist: any endpoint you forget (like
    # /api/auth/me) falls through to Apache and returns a bogus 401/404.
    # =====================================================================
    ProxyRequests Off
    ProxyPreserveHost On          # backend must see Host: talo.cortexcraft.com
    RequestHeader set X-Forwarded-Proto "https"   # so the app knows it's HTTPS

    # Pick ONE upstream:
    #  (A) backend reachable over the API subdomain (needs SSLProxyEngine On):
    SSLProxyEngine On
    ProxyPass         /api/  https://apis.talo.cortexcraft.com/api/
    ProxyPassReverse  /api/  https://apis.talo.cortexcraft.com/api/
    #
    #  (B) backend/nginx reachable internally (preferred if co-located; then
    #      DROP the SSLProxyEngine + the two https lines above and use these):
    #  ProxyPass         /api/  http://127.0.0.1:5000/api/
    #  ProxyPassReverse  /api/  http://127.0.0.1:5000/api/
    #      NOTE: your currently-working /api/health already proxies to an
    #      nginx upstream (Server: nginx/1.31.1). Reuse that SAME upstream
    #      address here — just broaden it from specific paths to "/api/".

    # The app authenticates with its own httpOnly session cookie. NEVER put
    # Apache Basic/Digest auth on /api/ or you recreate the 401.
    <Location "/api/">
        Require all granted
    </Location>

    # =====================================================================
    # SPA — static files + client-side routing fallback for everything else.
    # =====================================================================
    DocumentRoot /var/www/talo
    <Directory /var/www/talo>
        Options -Indexes +FollowSymLinks
        AllowOverride None
        Require all granted
        # Any non-file path (/dashboard, /explorer, ...) serves index.html so
        # the React router can handle it. This does NOT affect /api/ — that is
        # already handled by ProxyPass above.
        FallbackResource /index.html
    </Directory>

    ErrorLog  ${APACHE_LOG_DIR}/talo_error.log
    CustomLog ${APACHE_LOG_DIR}/talo_access.log combined
</VirtualHost>
```

Enable and reload:

```bash
sudo a2ensite talo.cortexcraft.com.conf
sudo apache2ctl configtest      # must print: Syntax OK
sudo systemctl reload apache2
```

---

## 2. ProxyPass / ProxyPassReverse — the rules that matter

| Directive | Purpose |
|---|---|
| `ProxyPass /api/ <upstream>/api/` | Sends **every** `/api/*` request to the backend (health, OAuth, `/api/auth/me`, logout, connections, chat…). Replaces the partial allowlist. |
| `ProxyPassReverse /api/ <upstream>/api/` | Rewrites backend redirect `Location` headers back to the public host. |
| `ProxyPreserveHost On` | Backend receives `Host: talo.cortexcraft.com`, so its OAuth `redirect_uri` and session-cookie domain resolve to the public host (same-origin → the cookie is stored for `talo.cortexcraft.com` and sent to `/api/auth/me`). |
| `RequestHeader set X-Forwarded-Proto "https"` | The backend reads this to emit `https` callback URLs and honor `Secure` cookies (see `app/auth/client_redirect.py: request_origin`). |
| `Require all granted` on `/api/` | Guarantees no Apache-level auth intercepts the API. |

Do **not** add `ProxyPassReverseCookieDomain` — the backend already scopes the
session cookie correctly for a same-origin host (`app/auth/session.py`).

---

## 3. Required environment variables (backend `.env`)

These follow the repo's split OAuth/redirect logic; **redirect URIs are left
unchanged** as requested — they already work.

```bash
# Same-origin public host
FRONTEND_URL=https://talo.cortexcraft.com
GOOGLE_ALLOWED_ORIGINS=https://talo.cortexcraft.com,https://apis.talo.cortexcraft.com

# Session cookie — HTTPS + same-site. Leave DOMAIN unset: the backend
# auto-derives it (host-only for same-origin, shared-parent for split subdomains).
SESSION_COOKIE_SECURE=true
SESSION_COOKIE_SAMESITE=Lax
# SESSION_COOKIE_DOMAIN=            # leave unset

# OAuth redirect URIs — DO NOT CHANGE (already registered and working):
# GOOGLE_OAUTH_REDIRECT_URI / MICROSOFT_OAUTH_REDIRECT_URI stay as configured.
```

No frontend env var is needed: the SPA calls the API with **relative** `/api/`
paths (correct for same-origin), which is exactly why the Apache proxy must
cover the whole `/api/` prefix.

---

## 4. Deployment instructions (server administrator)

1. `sudo a2enmod proxy proxy_http ssl headers rewrite`
2. Build & copy the SPA: `cd frontend && npm ci && npm run build && sudo cp -r dist/* /var/www/talo/`
3. Install the VirtualHost from §1 (keep your real TLS cert paths).
4. Choose the upstream in §1 — **reuse the same backend address your current,
   working `/api/health` ProxyPass points at**, just widened to `/api/`.
5. `sudo apache2ctl configtest` → must say **Syntax OK**.
6. `sudo systemctl reload apache2`
7. Verify — every line must show `Server: nginx` or `Server: gunicorn`,
   **never** `Server: Apache`:
   ```bash
   for p in /api/health /api/auth/me /api/auth/logout /api/connections \
            /api/chat/conversations /api/brief; do
     printf "%-28s " "$p"
     curl -s -D - -o /dev/null "https://talo.cortexcraft.com$p" \
       | grep -i '^server:'
   done
   ```
   `/api/auth/me` should now return the backend's JSON
   `{"error":"unauthorized",...}` (401 is correct when *unauthenticated*) from
   gunicorn — not Apache's HTML page.
8. Browser test: sign in with Google **and** Microsoft → `/dashboard?signed_in=1`
   → the SPA's `GET /api/auth/me` returns **200** with the user → dashboard stays.

---

## 5. Why `/api/auth/me` returns Apache's 401 instead of reaching the backend

The current Apache vhost forwards only a hand-picked subset of `/api/` paths and
lets the rest fall through to Apache's own handler. Proven live:

```
talo.cortexcraft.com/api/health              200  Server: nginx/1.31.1   ✅ proxied
talo.cortexcraft.com/api/auth/login/google   200  Server: nginx/1.31.1   ✅ proxied
talo.cortexcraft.com/api/auth/signin/microsoft 200 Server: nginx/1.31.1  ✅ proxied
talo.cortexcraft.com/api/auth/me             401  Server: Apache/2.4.66  ❌ NOT proxied
talo.cortexcraft.com/api/connections         401  Server: Apache/2.4.66  ❌ NOT proxied

apis.talo.cortexcraft.com/api/auth/me        401  Server: gunicorn       ← backend is fine
```

`/api/auth/me` is **not** in Apache's proxy list, so Apache serves it locally.
The path isn't a real file and sits under an auth-gated scope, so Apache answers
with its `mod_auth` page: *"This server could not verify that you are
authorized…"*. The request never reaches Flask, so the session cookie is never
even inspected.

This is why the failure is **provider-independent** (Google and Microsoft break
identically) and why no backend/session/cookie change can fix it — the request
dies at the proxy. The identical request sent straight to the backend
(`apis.…/api/auth/me`, bypassing Apache) reaches gunicorn and returns the app's
proper JSON. Forwarding the whole `/api/` prefix (§1) removes the interception;
the already-correct backend then authenticates the cookie and returns **200**.
