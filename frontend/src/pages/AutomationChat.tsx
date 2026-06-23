import { useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth/useAuth";
import ActionPreview from "../components/ActionPreview";

const EXAMPLES = [
  "Find unread emails from my clients.",
  "Find a free 30-minute slot tomorrow.",
  "Create a calendar event and Google Meet link.",
  "Search my contacts for Alex.",
  "Find places near Connaught Place, New Delhi.",
  "Distance from Mumbai Airport to Gateway of India.",
];

interface Suggestion {
  tool: string;
  params: Record<string, unknown>;
  mode?: string;
  requires_confirmation?: boolean;
  connected?: boolean;
}

interface ExecOutcome {
  mode: string;
  tool: string;
  executed?: boolean;
  requires_confirmation?: boolean;
  preview?: Record<string, unknown>;
  result?: unknown;
}

export default function AutomationChat() {
  const { user } = useAuth();
  const instructionRef = useRef<HTMLTextAreaElement | null>(null);
  const [instruction, setInstruction] = useState("");
  const [suggestions, setSuggestions] = useState<Suggestion[]>([]);
  const [tool, setTool] = useState("");
  const [paramsText, setParamsText] = useState("{}");
  const [pending, setPending] = useState<{ tool: string; params: any; preview: Record<string, unknown> } | null>(null);
  const [result, setResult] = useState<unknown>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const selectedSuggestion = suggestions.find((s) => s.tool === tool);
  const selectedNeedsApproval = Boolean(selectedSuggestion?.requires_confirmation);

  useLayoutEffect(() => {
    const textarea = instructionRef.current;
    if (!textarea) return;

    const maxHeight = 260;
    textarea.style.height = "auto";
    textarea.style.height = `${Math.min(textarea.scrollHeight, maxHeight)}px`;
    textarea.style.overflowY = textarea.scrollHeight > maxHeight ? "auto" : "hidden";
  }, [instruction]);

  function parseParams(): any {
    try {
      return paramsText.trim() ? JSON.parse(paramsText) : {};
    } catch {
      throw new Error("Parameters must be valid JSON.");
    }
  }

  async function interpret() {
    setError(""); setResult(null); setPending(null);
    setBusy(true);
    try {
      const data = await api.post<{ suggestions: Suggestion[] }>("/api/automation/interpret", { instruction });
      setSuggestions(data.suggestions);
      if (data.suggestions[0]) selectSuggestion(data.suggestions[0]);
      if (data.suggestions.length === 0) setError("No matching tool. Try rephrasing, or pick a tool manually.");
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  function selectSuggestion(s: Suggestion) {
    setTool(s.tool);
    setParamsText(JSON.stringify(s.params || {}, null, 2));
    setResult(null); setPending(null); setError("");
  }

  async function run() {
    setError(""); setResult(null); setPending(null);
    setBusy(true);
    try {
      const params = parseParams();
      const data = await api.post<ExecOutcome>("/api/automation/execute", { tool, params });
      if (data.mode === "write" && !data.executed) {
        setPending({ tool: data.tool, params, preview: data.preview || {} });
      } else {
        setResult(data.result);
      }
    } catch (e: any) {
      setError(e.payload?.message || e.message);
    } finally {
      setBusy(false);
    }
  }

  async function approve() {
    if (!pending) return;
    setBusy(true); setError("");
    try {
      const data = await api.post<ExecOutcome>("/api/automation/approve", { tool: pending.tool, params: pending.params });
      setResult(data.result);
      setPending(null);
    } catch (e: any) {
      setError(e.payload?.message || e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <div className="topbar">
        <div className="wrap row spread">
          <div className="brand">Google Automation Hub</div>
          <div className="row">
            <Link className="navlink" to="/dashboard">Dashboard</Link>
            <span className="muted">{user?.email}</span>
          </div>
        </div>
      </div>

      <div className="wrap">
        <h2>What would you like to automate?</h2>
        <div className="chatbox">
          <textarea
            ref={instructionRef}
            className="auto-grow"
            placeholder="e.g. Find unread emails, or: Distance from A to B"
            value={instruction}
            onChange={(e) => setInstruction(e.target.value)}
          />
          <button className="btn primary" disabled={busy || !instruction.trim()} onClick={interpret}>
            Interpret
          </button>
        </div>

        <div className="examples">
          {EXAMPLES.map((ex) => (
            <span key={ex} className="chip" onClick={() => setInstruction(ex)}>{ex}</span>
          ))}
        </div>

        {error && <div className="banner err">{error}</div>}

        {suggestions.length > 0 && (
          <div className="panel">
            <h3 style={{ marginTop: 0 }}>Suggested tools</h3>
            {suggestions.map((s) => (
              <div key={s.tool} className="suggestion">
                <div>
                  <b>{s.tool}</b>{" "}
                  {s.requires_confirmation ? <span className="pill exp">preview then approve</span> : <span className="pill ok">read-only</span>}{" "}
                  {s.connected === false && <span className="pill no">not connected</span>}
                </div>
                <button className="btn" onClick={() => selectSuggestion(s)}>Select</button>
              </div>
            ))}
          </div>
        )}

        {tool && (
          <div className="panel">
            <h3 style={{ marginTop: 0 }}>Run: <code>{tool}</code></h3>
            <p className="muted">
              {selectedNeedsApproval
                ? "This will only show a preview first. The email is not sent until you approve the preview."
                : "Parameters (JSON). Read tools run immediately."}
            </p>
            <textarea
              style={{ width: "100%", minHeight: 120, fontFamily: "monospace" }}
              value={paramsText}
              onChange={(e) => setParamsText(e.target.value)}
            />
            <div className="row" style={{ marginTop: 12 }}>
              <button className="btn primary" disabled={busy} onClick={run}>
                {selectedNeedsApproval ? "Preview action" : "Run"}
              </button>
            </div>
          </div>
        )}

        {pending && (
          <ActionPreview
            tool={pending.tool}
            preview={pending.preview}
            busy={busy}
            onApprove={approve}
            onReject={() => setPending(null)}
          />
        )}

        {result !== null && (
          <div className="panel">
            <h3 style={{ marginTop: 0 }}>Result</h3>
            <pre className="json">{JSON.stringify(result, null, 2)}</pre>
          </div>
        )}
      </div>
    </>
  );
}
