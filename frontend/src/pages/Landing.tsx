import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { Link } from "react-router-dom";
import { api, ApiError } from "../api/client";
import { useAuth } from "../auth/useAuth";

const AUTH_ERRORS: Record<string, string> = {
  invalid_state: "Your sign-in session expired. Please try again.",
  token_exchange_failed: "Could not complete Google sign-in. Please try again.",
  invalid_id_token: "Google sign-in could not be verified. Please try again.",
  access_denied: "You declined the Google permission request.",
};

// Maps the backend's email/password error slugs to friendly copy.
const PASSWORD_ERRORS: Record<string, string> = {
  weak_password: "Password must be at least 12 characters.",
  breached_password: "That password has appeared in a data breach. Please choose another.",
  email_taken: "An account with this email already exists — try logging in instead.",
  invalid_credentials: "Incorrect email or password.",
  account_locked: "Too many attempts. Please try again in about 15 minutes.",
  invalid_request: "Enter a valid email and password.",
};

interface HealthResponse {
  status: string;
  app?: string;
  missing_config?: string[];
  maps_configured?: boolean;
}

type NoticeKind = "checking" | "ok" | "warn" | "err";

interface Notice {
  kind: NoticeKind;
  message: string;
}

function apiErrorMessage(err: unknown) {
  const payload = (err as { payload?: ApiError }).payload;
  if (payload?.error === "oauth_not_configured") {
    const missing = Array.isArray(payload.missing_config) ? payload.missing_config.join(", ") : "";
    return missing
      ? `Backend called, but Google OAuth is missing: ${missing}.`
      : "Backend called, but Google OAuth is not configured.";
  }
  return payload?.message || (err instanceof Error ? err.message : "Could not call backend.");
}

export default function Landing() {
  const { loginWithGoogle, loginWithMicrosoft, loginWithPassword, registerWithPassword } = useAuth();
  const params = new URLSearchParams(window.location.search);
  const error = params.get("auth_error");
  const [backend, setBackend] = useState<Notice>({
    kind: "checking",
    message: "Checking backend: GET /api/health",
  });
  const [signin, setSignin] = useState<Notice | null>(null);

  // Email + password form.
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api.get<HealthResponse>("/api/health")
      .then((data) => {
        if (cancelled) return;
        const missing = data.missing_config || [];
        if (missing.length > 0) {
          setBackend({
            kind: "warn",
            message: `Backend reachable, but missing config: ${missing.join(", ")}.`,
          });
          return;
        }
        setBackend({ kind: "ok", message: "Backend reachable. OAuth config is ready." });
      })
      .catch((err) => {
        if (cancelled) return;
        setBackend({ kind: "err", message: apiErrorMessage(err) });
      });
    return () => {
      cancelled = true;
    };
  }, []);

  async function handleGoogleSignIn() {
    setSignin({ kind: "checking", message: "Calling backend: GET /api/auth/login/google" });
    try {
      const authorizationUrl = await loginWithGoogle();
      setSignin({ kind: "ok", message: "Backend replied. Redirecting to Google..." });
      window.location.href = authorizationUrl;
    } catch (err) {
      setSignin({ kind: "err", message: apiErrorMessage(err) });
    }
  }

  async function handleMicrosoftSignIn() {
    setSignin({ kind: "checking", message: "Calling backend: GET /api/auth/signin/microsoft" });
    try {
      const authorizationUrl = await loginWithMicrosoft();
      setSignin({ kind: "ok", message: "Backend replied. Redirecting to Microsoft..." });
      window.location.href = authorizationUrl;
    } catch (err) {
      setSignin({ kind: "err", message: apiErrorMessage(err) });
    }
  }

  async function handlePasswordSubmit(e: FormEvent) {
    e.preventDefault();
    if (submitting) return;
    setSignin(null);
    setSubmitting(true);
    try {
      if (mode === "register") {
        await registerWithPassword(email.trim(), password);
      } else {
        await loginWithPassword(email.trim(), password);
      }
      // On success `user` is set; App redirects "/" to /dashboard automatically.
    } catch (err) {
      const payload = (err as { payload?: ApiError }).payload;
      // A password account that turns out to be OAuth-only: guide, don't dead-end.
      if (payload?.error === "account_exists_use_oauth") {
        setSignin({ kind: "warn", message: "This email is registered with Google or Microsoft — use one of the buttons above." });
      } else {
        setSignin({ kind: "err", message: PASSWORD_ERRORS[payload?.error || ""] || apiErrorMessage(err) });
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="wrap">
      <div className="hero">
        <h1>Google Automation Hub</h1>
        <p>
          Connect your Google services and automate everyday work safely. Nothing is sent,
          created, or deleted without your explicit approval.
        </p>

        {error && (
          <div className="banner err" style={{ maxWidth: 560, margin: "0 auto 20px" }}>
            {AUTH_ERRORS[error] || "Sign-in failed. Please try again."}
          </div>
        )}

        <div className={`statusline ${backend.kind}`}>
          <span className="statusdot" aria-hidden />
          <span>{backend.message}</span>
        </div>

        {signin && (
          <div className={`banner ${signin.kind === "err" ? "err" : signin.kind === "warn" ? "warn" : "ok"}`} style={{ maxWidth: 560, margin: "0 auto 20px" }}>
            {signin.message}
          </div>
        )}

        <button className="gbtn" onClick={handleGoogleSignIn} disabled={signin?.kind === "checking"}>
          <svg className="glogo" viewBox="0 0 48 48" aria-hidden>
            <path fill="#EA4335" d="M24 9.5c3.5 0 6.6 1.2 9 3.6l6.7-6.7C35.6 2.6 30.1 0 24 0 14.6 0 6.4 5.4 2.5 13.3l7.8 6.1C12.2 13.2 17.6 9.5 24 9.5z" />
            <path fill="#4285F4" d="M46.5 24.5c0-1.6-.1-3.1-.4-4.5H24v9h12.7c-.6 3-2.3 5.5-4.8 7.2l7.4 5.7c4.3-4 6.2-9.9 6.2-17.4z" />
            <path fill="#FBBC05" d="M10.3 28.4c-.5-1.4-.8-2.9-.8-4.4s.3-3 .8-4.4l-7.8-6.1C.9 16.5 0 20.1 0 24s.9 7.5 2.5 10.5l7.8-6.1z" />
            <path fill="#34A853" d="M24 48c6.1 0 11.3-2 15.1-5.5l-7.4-5.7c-2 1.4-4.7 2.3-7.7 2.3-6.4 0-11.8-3.7-13.7-8.9l-7.8 6.1C6.4 42.6 14.6 48 24 48z" />
          </svg>
          {signin?.kind === "checking" ? "Calling backend..." : "Continue with Google"}
        </button>

        <button className="gbtn" onClick={handleMicrosoftSignIn} disabled={signin?.kind === "checking"}>
          <svg className="glogo" viewBox="0 0 48 48" aria-hidden>
            <path fill="#F25022" d="M6 6h18v18H6z" />
            <path fill="#7FBA00" d="M24 6h18v18H24z" />
            <path fill="#00A4EF" d="M6 24h18v18H6z" />
            <path fill="#FFB900" d="M24 24h18v18H24z" />
          </svg>
          {signin?.kind === "checking" ? "Calling backend..." : "Continue with Microsoft"}
        </button>

        <div className="or-divider"><span>or {mode === "login" ? "sign in" : "sign up"} with email</span></div>

        <form className="cred-form" onSubmit={handlePasswordSubmit}>
          <input
            type="email"
            autoComplete="email"
            placeholder="you@example.com"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
          />
          <input
            type="password"
            autoComplete={mode === "login" ? "current-password" : "new-password"}
            placeholder={mode === "login" ? "Password" : "Password (min 12 characters)"}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            minLength={mode === "register" ? 12 : undefined}
            required
          />
          <button className="btn primary" type="submit" disabled={submitting}>
            {submitting ? "Please wait…" : mode === "login" ? "Log in" : "Create account"}
          </button>
        </form>

        <p className="cred-toggle">
          {mode === "login" ? "New here?" : "Already have an account?"}{" "}
          <button
            type="button"
            className="linklike"
            onClick={() => { setMode(mode === "login" ? "register" : "login"); setSignin(null); }}
          >
            {mode === "login" ? "Create an account" : "Log in instead"}
          </button>
        </p>

        <div className="permissions">
          <h3>What you can connect</h3>
          <ul>
            <li><b>Gmail</b> — search, read, and summarise email and attachments. Read-only: no sending, drafting, replying, or forwarding.</li>
            <li><b>Contacts</b> — search contacts (create/edit/delete needs approval).</li>
            <li><b>Calendar</b> — see events and free/busy (create/cancel needs approval).</li>
            <li><b>Tasks</b> — see tasks (create/complete/delete needs approval).</li>
            <li><b>Meet</b> — create meeting links via Calendar (needs approval).</li>
            <li><b>Maps</b> — place search, distances and directions.</li>
          </ul>
          <p className="muted">
            We use official Google OAuth. We never see your Google password. You can disconnect any
            service at any time, which deletes the stored authorization.
          </p>
        </div>

        <p className="muted" style={{ marginTop: 24 }}>
          Developer? Open the <Link className="linklike" to="/explorer">API Explorer</Link> to see
          and call every backend endpoint.
        </p>
      </div>
    </div>
  );
}
