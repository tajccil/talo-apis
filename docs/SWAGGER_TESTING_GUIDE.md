# Manual API testing via Swagger

How to exercise any backend endpoint by hand — using the account/profile
erasure endpoint (`DELETE /api/profile/erasure`, US-E2-API-3) as the worked
example, since that's the one most recently extended.

## 1. Open Swagger UI

The backend serves an interactive Swagger UI directly — no separate tool
needed.

- **Local dev:** http://localhost:5000/api/docs (or the friendlier alias
  http://localhost:5000/api/swagger — both render the same live spec)
- The raw OpenAPI 3.1 spec is at http://localhost:5000/api/openapi.json
- A flat JSON list of every route (handy for scripting) is at
  http://localhost:5000/api/developer/routes
- All four are gated by `ENABLE_API_DOCS` (on by default in dev; set to
  `false` to remove them entirely in a real production deployment).

## 2. Get a bearer token

Almost every route requires `Authorization: Bearer <token>`. The quickest way
to get one **from inside Swagger itself** — no separate login page needed:

1. In the Swagger UI, find **`POST /api/auth/register`**, click **"Try it
   out"**, and submit a body like:
   ```json
   { "email": "you+test@example.com", "password": "SomeStrongPassword9!" }
   ```
2. The response body contains a `token` field:
   ```json
   { "token": "eyJhbGciOiJIUzI1NiIs...", "user": { "...": "..." }, "created": true }
   ```
3. Copy just the token string (no `Bearer ` prefix).
4. Already have an account? Use **`POST /api/auth/login`** instead with the
   same email/password — same response shape.

## 3. Authorize Swagger with the token

1. Click the green **"Authorize"** button (top-right of the Swagger page —
   there's a padlock icon next to it).
2. Under `bearerAuth`, paste the token (still no `Bearer ` prefix — Swagger
   adds that for you) and click **Authorize**, then **Close**.
3. Every route marked with a padlock icon now sends that token automatically.
   You'll see this on every `"auth": true` route from
   `/api/developer/routes`.

## 4. Worked example: testing account/profile erasure

1. **(Optional) Create some data first**, so you can see it actually get
   removed — e.g. `PUT /api/profile` with `{"display_name": "Test"}`, or add
   a family member via `POST /api/family-members`.
2. Find **`DELETE /api/profile/erasure`**, click "Try it out", and submit:
   ```json
   { "password": "SomeStrongPassword9!" }
   ```
3. **Expected responses:**

   | Scenario | Status | Body |
   |---|---|---|
   | Not authorized (no/expired token) | `401` | `{"error": "unauthorized", ...}` |
   | Wrong password | `403` | `{"error": "Password verification failed."}` |
   | Correct password | `200` | `{"success": true, "message": "Account data erased successfully."}` |
   | Same request again (idempotent) | `200` | same as above — every collection is already empty, so it just records zero counts |

4. **Verify it actually erased something:** try `GET /api/profile` with the
   *same token* right after a successful erasure — it now returns `401`,
   because erasure also invalidates every active session (bumps
   `session_epoch`). You'll need to register/login again to keep testing.
5. See `API_DOCUMENTATION.md` §24 for the full list of collections this
   endpoint erases, and what's deliberately preserved (`User`,
   `ConnectedAccount`, OAuth tokens).

## 5. Testing any other endpoint

The same pattern applies everywhere: Authorize once, then "Try it out" on any
route. A few things worth knowing:

- **Path parameters** (`{conversation_id}`, `{workflow_id}`, etc.) — Swagger
  gives you an input box per parameter; get a real id first from that
  resource's `POST`/`GET` (list) route.
- **Routes that cost real money/quota** (`GET /api/weather`, `POST
  /api/maps/*`) call live Google APIs with a server-side key — test sparingly.
  These both already have their own caching (weather: 15 min, shared across
  users by location — see `docs/solutions/` for the fix) so repeat identical
  queries are cheap, but a brand-new query is a real external call.
- **OAuth connect routes** (`POST /api/connections/{service}/connect`,
  `GET /api/auth/login/google`, etc.) return an `authorization_url` /
  redirect for the *browser* to follow — Swagger can show you the response,
  but completing the actual Google/Microsoft consent screen needs a real
  browser, not Swagger's "Try it out".
- **Streaming routes** (`POST /api/automation/chat/stream`,
  `GET /api/jobs/{id}/stream`) — Swagger UI doesn't render Server-Sent Events
  nicely; use `curl -N` or the actual frontend for those.

## 6. Testing via curl instead

If you'd rather script it than click through Swagger:

```bash
# Register + capture the token
TOKEN=$(curl -s -X POST http://localhost:5000/api/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"you@example.com","password":"SomeStrongPassword9!"}' \
  | python3 -c "import json,sys; print(json.load(sys.stdin)['token'])")

# Use it on any authenticated route
curl -s http://localhost:5000/api/profile -H "Authorization: Bearer $TOKEN"

# Erasure
curl -s -X DELETE http://localhost:5000/api/profile/erasure \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"password":"SomeStrongPassword9!"}'
```
