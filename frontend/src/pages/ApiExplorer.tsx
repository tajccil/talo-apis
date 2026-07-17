import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../auth/useAuth";
import {
  API_CATALOG,
  Endpoint,
  EndpointGroup,
  HttpMethod,
  pathParamNames,
} from "../lib/apiCatalog";
import { loadLiveCatalog } from "../lib/openapiToCatalog";

// -----------------------------------------------------------------------------
// API Explorer — a reference/developer console that surfaces EVERY backend
// endpoint and lets you exercise it. This page is only in the reference
// frontend; it does not affect the production app.
//
// Source of truth is the backend's LIVE OpenAPI spec (GET /api/openapi.json),
// derived from app.url_map — so every registered route (including brand-new
// blueprints) appears here automatically, with no manual catalog edits. The
// bundled static API_CATALOG is only an offline fallback if the spec can't load.
// -----------------------------------------------------------------------------

interface ResultState {
  status: number;
  ok: boolean;
  ms: number;
  contentType: string;
  body?: string;
  imageUrl?: string;
  error?: string;
}

// Substitute :params, keep segments that stay unfilled visible so the URL is
// obviously incomplete rather than silently wrong.
function buildUrl(path: string, pathValues: Record<string, string>, query: Record<string, string>): string {
  let url = path.replace(/:([a-zA-Z_]+)/g, (_, name) => encodeURIComponent(pathValues[name] || `:${name}`));
  const qs = Object.entries(query)
    .filter(([, v]) => v !== "" && v != null)
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`)
    .join("&");
  return qs ? `${url}?${qs}` : url;
}

function EndpointCard({ ep }: { ep: Endpoint }) {
  const [open, setOpen] = useState(false);
  const paramNames = useMemo(() => pathParamNames(ep.path), [ep.path]);

  const [pathValues, setPathValues] = useState<Record<string, string>>({});
  const [queryValues, setQueryValues] = useState<Record<string, string>>({});
  const [body, setBody] = useState<string>(ep.bodyExample ?? "");
  const [file, setFile] = useState<File | null>(null);
  const [extraFields, setExtraFields] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<ResultState | null>(null);

  async function send() {
    setBusy(true);
    setResult(null);
    const url = buildUrl(ep.path, pathValues, queryValues);
    const started = performance.now();
    try {
      let res: Response;

      if (ep.multipart) {
        const form = new FormData();
        if (file) form.append(ep.multipart.fileField, file);
        for (const [k, v] of Object.entries(extraFields)) if (v) form.append(k, v);
        res = await fetch(url, { method: ep.method, credentials: "include", body: form });
      } else {
        const hasBody =
          ep.bodyExample != null &&
          (ep.method === "POST" || ep.method === "PATCH" || ep.method === "PUT");
        res = await fetch(url, {
          method: ep.method,
          credentials: "include",
          headers: hasBody ? { "Content-Type": "application/json" } : undefined,
          body: hasBody && body.trim() ? body : undefined,
        });
      }

      const ms = Math.round(performance.now() - started);
      const contentType = res.headers.get("content-type") || "";

      if (ep.binary || contentType.startsWith("image/")) {
        const blob = await res.blob();
        setResult({
          status: res.status,
          ok: res.ok,
          ms,
          contentType,
          imageUrl: contentType.startsWith("image/") ? URL.createObjectURL(blob) : undefined,
          body: contentType.startsWith("image/") ? undefined : `(${blob.size} bytes of ${contentType || "binary"})`,
        });
        return;
      }

      const text = await res.text();
      let pretty = text;
      try {
        pretty = JSON.stringify(JSON.parse(text), null, 2);
      } catch {
        /* leave as-is (SSE stream, HTML, etc.) */
      }
      setResult({ status: res.status, ok: res.ok, ms, contentType, body: pretty });
    } catch (err) {
      setResult({
        status: 0,
        ok: false,
        ms: Math.round(performance.now() - started),
        contentType: "",
        error: err instanceof Error ? err.message : "Request failed — is the backend running on :5000?",
      });
    } finally {
      setBusy(false);
    }
  }

  const previewUrl = buildUrl(ep.path, pathValues, queryValues);

  return (
    <div className={`ep ${open ? "open" : ""}`}>
      <button className="ep-head" onClick={() => setOpen((o) => !o)}>
        <span className={`method ${ep.method.toLowerCase()}`}>{ep.method}</span>
        <code className="ep-path">{ep.path}</code>
        <span className="ep-summary">{ep.summary}</span>
        {ep.auth && <span className="ep-badge" title="Requires a signed-in session">auth</span>}
        {ep.stream && <span className="ep-badge stream">SSE</span>}
        <span className="ep-caret" aria-hidden>{open ? "−" : "+"}</span>
      </button>

      {open && (
        <div className="ep-body">
          {ep.note && <p className="muted ep-note">{ep.note}</p>}

          {paramNames.length > 0 && (
            <div className="ep-fields">
              <label className="ep-label">Path parameters</label>
              {paramNames.map((name) => {
                const meta = ep.pathParams?.find((p) => p.name === name);
                return (
                  <div key={name} className="ep-field">
                    <span className="ep-fieldname">{name}</span>
                    <input
                      value={pathValues[name] || ""}
                      placeholder={meta?.placeholder || name}
                      onChange={(e) => setPathValues((v) => ({ ...v, [name]: e.target.value }))}
                    />
                    {meta?.note && <small className="muted">{meta.note}</small>}
                  </div>
                );
              })}
            </div>
          )}

          {ep.query && ep.query.length > 0 && (
            <div className="ep-fields">
              <label className="ep-label">Query parameters</label>
              {ep.query.map((q) => (
                <div key={q.name} className="ep-field">
                  <span className="ep-fieldname">{q.name}</span>
                  <input
                    value={queryValues[q.name] || ""}
                    placeholder={q.placeholder || q.name}
                    onChange={(e) => setQueryValues((v) => ({ ...v, [q.name]: e.target.value }))}
                  />
                  {q.note && <small className="muted">{q.note}</small>}
                </div>
              ))}
            </div>
          )}

          {ep.multipart && (
            <div className="ep-fields">
              <label className="ep-label">Upload ({ep.multipart.fileField})</label>
              <input type="file" onChange={(e) => setFile(e.target.files?.[0] || null)} />
              {ep.multipart.extraFields?.map((f) => (
                <div key={f.name} className="ep-field">
                  <span className="ep-fieldname">{f.name}</span>
                  <input
                    value={extraFields[f.name] || ""}
                    placeholder={f.placeholder || f.name}
                    onChange={(e) => setExtraFields((v) => ({ ...v, [f.name]: e.target.value }))}
                  />
                </div>
              ))}
            </div>
          )}

          {ep.bodyExample != null && !ep.multipart && ep.method !== "GET" && ep.method !== "DELETE" && (
            <div className="ep-fields">
              <label className="ep-label">Request body (JSON)</label>
              <textarea
                className="ep-body-editor"
                spellCheck={false}
                value={body}
                onChange={(e) => setBody(e.target.value)}
                rows={Math.min(14, (body.match(/\n/g)?.length || 0) + 2)}
              />
            </div>
          )}

          <div className="ep-actions">
            <code className="ep-preview" title="Request URL">{ep.method} {previewUrl}</code>
            <button className="btn primary" onClick={send} disabled={busy}>
              {busy ? "Sending…" : "Send"}
            </button>
          </div>

          {result && (
            <div className={`ep-result ${result.ok ? "ok" : "err"}`}>
              <div className="ep-result-head">
                {result.error ? (
                  <span className="status err">network error</span>
                ) : (
                  <span className={`status ${result.ok ? "ok" : "err"}`}>{result.status}</span>
                )}
                <span className="muted">{result.ms} ms</span>
                {result.contentType && <span className="muted ct">{result.contentType.split(";")[0]}</span>}
              </div>
              {result.error ? (
                <pre className="ep-out">{result.error}</pre>
              ) : result.imageUrl ? (
                <img className="ep-image" src={result.imageUrl} alt="response" />
              ) : (
                <pre className="ep-out">{result.body}</pre>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function Group({ group }: { group: EndpointGroup }) {
  return (
    <section className="ep-group" id={group.name.toLowerCase()}>
      <div className="ep-group-head">
        <h2>{group.name}</h2>
        <span className="muted">{group.endpoints.length} endpoints</span>
      </div>
      <p className="muted ep-group-blurb">{group.blurb}</p>
      <div className="ep-list">
        {group.endpoints.map((ep) => (
          <EndpointCard key={`${ep.method} ${ep.path}`} ep={ep} />
        ))}
      </div>
    </section>
  );
}

const METHODS: HttpMethod[] = ["GET", "POST", "PUT", "PATCH", "DELETE"];

export default function ApiExplorer() {
  const { user, logout } = useAuth();
  const [q, setQ] = useState("");
  const [methodFilter, setMethodFilter] = useState<HttpMethod | "ALL">("ALL");

  // Prefer the live spec (auto-discovers every route); fall back to the bundled
  // static catalog if it can't be fetched (backend down / API docs disabled).
  const [catalog, setCatalog] = useState<EndpointGroup[]>(API_CATALOG);
  const [source, setSource] = useState<"live" | "static">("static");
  useEffect(() => {
    let alive = true;
    loadLiveCatalog().then((groups) => {
      if (alive && groups) {
        setCatalog(groups);
        setSource("live");
      }
    });
    return () => {
      alive = false;
    };
  }, []);

  const total = useMemo(() => catalog.reduce((n, g) => n + g.endpoints.length, 0), [catalog]);

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return catalog.map((g) => ({
      ...g,
      endpoints: g.endpoints.filter((ep) => {
        if (methodFilter !== "ALL" && ep.method !== methodFilter) return false;
        if (!needle) return true;
        return (
          ep.path.toLowerCase().includes(needle) ||
          ep.summary.toLowerCase().includes(needle) ||
          g.name.toLowerCase().includes(needle)
        );
      }),
    })).filter((g) => g.endpoints.length > 0);
  }, [q, methodFilter, catalog]);

  const shown = filtered.reduce((n, g) => n + g.endpoints.length, 0);

  return (
    <>
      <div className="topbar">
        <div className="wrap row spread">
          <div className="brand">API Explorer</div>
          <div className="row">
            <Link className="navlink" to="/dashboard">Dashboard</Link>
            <Link className="navlink" to="/automation">Automation</Link>
            {user ? (
              <>
                <span className="muted email hide-sm">{user.email}</span>
                <button className="btn" onClick={logout}>Sign out</button>
              </>
            ) : (
              <Link className="navlink" to="/">Sign in</Link>
            )}
          </div>
        </div>
      </div>

      <div className="wrap">
        <div className="ep-intro">
          <h1 style={{ margin: "0 0 6px" }}>Backend function explorer</h1>
          <p className="muted" style={{ margin: 0 }}>
            Every backend endpoint ({total} total), grouped by area. Expand one to fill in
            parameters and call it live. Requests use your session cookie, so sign in first for
            the <span className="ep-badge">auth</span> routes. This page is reference-only — it
            does not change the production frontend.
          </p>
          <p className="muted" style={{ margin: "6px 0 0", fontSize: 13 }}>
            {source === "live"
              ? "Auto-discovered from the live OpenAPI spec (/api/openapi.json) — new routes appear here automatically."
              : "Showing the bundled offline list (couldn't reach /api/openapi.json)."}{" "}
            Full Swagger UI: <a href="/api/swagger" target="_blank" rel="noreferrer">/api/swagger</a>.
          </p>
        </div>

        {!user && (
          <div className="banner warn">
            You are not signed in. Endpoints marked <b>auth</b> will return 401 until you{" "}
            <Link to="/">sign in</Link> (or use the Auth section below to register/login).
          </div>
        )}

        <div className="ep-toolbar">
          <input
            className="ep-search"
            placeholder="Search endpoints… (path, description, area)"
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
          <div className="ep-method-filter">
            <button
              className={`chip ${methodFilter === "ALL" ? "active" : ""}`}
              onClick={() => setMethodFilter("ALL")}
            >
              All
            </button>
            {METHODS.map((m) => (
              <button
                key={m}
                className={`chip ${m.toLowerCase()} ${methodFilter === m ? "active" : ""}`}
                onClick={() => setMethodFilter(m)}
              >
                {m}
              </button>
            ))}
          </div>
          <span className="muted ep-count">{shown} shown</span>
        </div>

        {filtered.length === 0 ? (
          <p className="muted">No endpoints match your search.</p>
        ) : (
          filtered.map((g) => <Group key={g.name} group={g} />)
        )}
      </div>
    </>
  );
}
