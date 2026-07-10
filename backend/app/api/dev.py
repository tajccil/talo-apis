"""Dev-only harness for driving the OAuth connect flows in a browser.

`/api/auth/login/microsoft` is `@login_required` and returns JSON, so it cannot
be exercised by pasting a URL: you need a session first, then a fetch, then a
redirect. This page does those three steps.

It is served from the backend so it shares an origin with the API -- no CORS,
and `return_to` can point back here once `http://localhost:5000` is in
ALLOWED_ORIGINS.

Disabled unless ``ENABLE_DEV_LOGIN_PAGE=true``. Never enable it in production:
it mints session tokens from a form.
"""
from __future__ import annotations

from flask import Blueprint, Response

dev_bp = Blueprint("dev", __name__, url_prefix="/api/dev")

_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>OAuth test harness</title>
<style>
  :root { color-scheme: light dark; }
  body { font: 15px/1.5 system-ui, sans-serif; max-width: 720px; margin: 2rem auto; padding: 0 1rem; }
  h1 { font-size: 1.4rem; }
  section { border: 1px solid #8883; border-radius: 8px; padding: 1rem 1.25rem; margin: 1rem 0; }
  section[data-done="1"] { border-color: #2a2; }
  h2 { font-size: 1rem; margin: 0 0 .75rem; }
  input { font: inherit; padding: .4rem .5rem; width: 260px; margin: 0 .25rem .5rem 0; }
  button { font: inherit; padding: .45rem .9rem; cursor: pointer; border-radius: 6px; border: 1px solid #8886; background: #8881; }
  button:hover { background: #8882; }
  button:disabled { opacity: .45; cursor: not-allowed; }
  pre { background: #8881; padding: .75rem; border-radius: 6px; overflow-x: auto; font-size: 13px; max-height: 320px; }
  .banner { padding: .75rem 1rem; border-radius: 6px; margin-bottom: 1rem; font-weight: 600; }
  .ok { background: #2a25; border: 1px solid #2a2; }
  .bad { background: #d335; border: 1px solid #d33; }
  .muted { opacity: .7; font-size: 13px; }
  code { background: #8882; padding: .1rem .3rem; border-radius: 3px; }
</style>
</head>
<body>
<h1>OAuth test harness <span class="muted">(dev only)</span></h1>
<div id="banner"></div>

<section id="s1">
  <h2>1. Sign in to this app</h2>
  <p class="muted">Microsoft connect requires an existing session. Register once, then Login.</p>
  <input id="email" type="email" autocomplete="off">
  <input id="password" type="password" autocomplete="off">
  <div>
    <button id="register">Register</button>
    <button id="login">Login</button>
    <button id="whoami">Who am I?</button>
    <button id="logout">Clear token</button>
  </div>
  <p class="muted" id="session">No token stored.</p>
</section>

<section id="s2">
  <h2>2. Connect Outlook calendar</h2>
  <p class="muted">
    Calls <code>GET /api/auth/login/microsoft</code> with your Bearer token, then
    redirects you to Microsoft's consent screen.
  </p>
  <button id="connect" disabled>Connect Microsoft</button>
</section>

<section id="s3">
  <h2>3. Prove it worked</h2>
  <p class="muted">Reads the unified calendar. Outlook events appear here once connected.</p>
  <button id="events" disabled>Fetch calendar events</button>
</section>

<h2>Log</h2>
<pre id="log">ready.</pre>

<p class="muted">
  Success redirects back here. Some failures (invalid state, token exchange) redirect to
  <code>FRONTEND_URL</code> instead, which is <code>http://localhost:8080</code> in dev.
  An <code>AADSTS50011</code> never redirects at all &mdash; Microsoft shows its own error page,
  which means the redirect URI is not registered.
</p>

<script>
const $ = (id) => document.getElementById(id);
const KEY = "gah_dev_token";
const log = (...parts) => {
  const line = parts.map(p => typeof p === "string" ? p : JSON.stringify(p, null, 2)).join(" ");
  $("log").textContent = line + "\\n\\n" + $("log").textContent;
};
const token = () => localStorage.getItem(KEY);

function refreshSession() {
  const t = token();
  $("session").textContent = t ? `Token stored (${t.length} chars).` : "No token stored.";
  $("connect").disabled = !t;
  $("events").disabled = !t;
  $("s1").dataset.done = t ? "1" : "0";
}

async function api(path, options = {}) {
  const headers = Object.assign({}, options.headers);
  if (token()) headers["Authorization"] = "Bearer " + token();
  if (options.body) headers["Content-Type"] = "application/json";
  const res = await fetch(path, Object.assign({}, options, { headers }));
  let body;
  try { body = await res.json(); } catch { body = await res.text(); }
  log(`${options.method || "GET"} ${path} -> ${res.status}`, body);
  return { res, body };
}

async function auth(path) {
  const { res, body } = await api(path, {
    method: "POST",
    body: JSON.stringify({ email: $("email").value, password: $("password").value }),
  });
  if (body && body.token) {
    localStorage.setItem(KEY, body.token);
    refreshSession();
  } else if (res.status === 409) {
    log("That email already exists -- click Login instead.");
  }
}

$("register").onclick = () => auth("/api/auth/register");
$("login").onclick = () => auth("/api/auth/login");
$("whoami").onclick = () => api("/api/auth/me");
$("logout").onclick = () => { localStorage.removeItem(KEY); refreshSession(); log("token cleared."); };
$("events").onclick = () => api("/api/calendar/events");

$("connect").onclick = async () => {
  const returnTo = location.origin + "/api/dev/login";
  const url = "/api/auth/login/microsoft?return_to=" + encodeURIComponent(returnTo);
  const { res, body } = await api(url);
  if (res.status === 200 && body.authorization_url) {
    log("redirecting to Microsoft...");
    location.href = body.authorization_url;
  } else if (res.status === 401) {
    log("Not signed in. Do step 1 first.");
  } else if (res.status === 503) {
    log("Microsoft OAuth is not configured. missing_config:", body.missing_config || []);
  } else if (res.status === 400) {
    log("return_to rejected. Add " + location.origin + " to GOOGLE_ALLOWED_ORIGINS.");
  }
};

(function showResult() {
  const q = new URLSearchParams(location.search);
  const ok = q.get("connected");
  const bad = q.get("connect_error");
  if (ok) {
    $("banner").className = "banner ok";
    $("banner").textContent = "Connected: " + ok;
    $("s2").dataset.done = "1";
    log("callback returned connected=" + ok);
  } else if (bad) {
    $("banner").className = "banner bad";
    $("banner").textContent = "Connect failed: " + bad;
    log("callback returned connect_error=" + bad);
  }
  if (ok || bad) history.replaceState({}, "", location.pathname);
})();

(function prefill() {
  $("email").value = "dev+" + Date.now() + "@example.com";
  $("password").value = "Str0ng!Passw0rd123";
  refreshSession();
})();
</script>
</body>
</html>
"""


@dev_bp.get("/login")
def login_page():
    """Browser harness: sign in, then drive the Microsoft connect flow."""
    return Response(_PAGE, mimetype="text/html")
