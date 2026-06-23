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
  clarification?: Clarification;
}

interface ClarifyingQuestion {
  field: string;
  question: string;
  input_type: "text" | "textarea" | "email_list" | "datetime";
  placeholder?: string;
}

interface Clarification {
  complete: boolean;
  missing_fields: string[];
  questions: ClarifyingQuestion[];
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
  const [clarificationAnswers, setClarificationAnswers] = useState<Record<string, string>>({});
  const [resolvedClarificationFields, setResolvedClarificationFields] = useState<string[]>([]);
  const selectedSuggestion = suggestions.find((s) => s.tool === tool);
  const selectedNeedsApproval = Boolean(selectedSuggestion?.requires_confirmation);
  const openQuestions = (selectedSuggestion?.clarification?.questions || []).filter(
    (q) => !resolvedClarificationFields.includes(q.field)
  );
  const needsDetails = openQuestions.length > 0;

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

  function safeParseParams(text: string): Record<string, unknown> {
    try {
      const parsed = text.trim() ? JSON.parse(text) : {};
      return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
    } catch {
      return {};
    }
  }

  function hasValue(value: unknown) {
    return value !== undefined && value !== null && value !== "" && !(Array.isArray(value) && value.length === 0);
  }

  function updateClarificationAnswer(field: string, value: string) {
    setClarificationAnswers((prev) => ({ ...prev, [field]: value }));
  }

  function answerToParam(question: ClarifyingQuestion, value: string) {
    if (question.input_type === "email_list") {
      return value.split(/[,\n;]/).map((item) => item.trim()).filter(Boolean);
    }
    if (question.input_type === "datetime" && value.length === 16) {
      return `${value}:00`;
    }
    return value;
  }

  function applyClarificationAnswers(): Record<string, unknown> | null {
    const missing = openQuestions.filter((q) => !hasValue(clarificationAnswers[q.field]));
    if (missing.length > 0) {
      setError(`Please answer: ${missing.map((q) => q.question).join(" ")}`);
      return null;
    }

    const nextParams = { ...parseParams() };
    let addedDateTime = false;
    for (const question of openQuestions) {
      const value = clarificationAnswers[question.field];
      nextParams[question.field] = answerToParam(question, value);
      if (question.input_type === "datetime") addedDateTime = true;
    }
    if (addedDateTime && !nextParams.timezone && (tool.startsWith("calendar_") || tool.startsWith("meet_"))) {
      nextParams.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Kolkata";
    }
    setParamsText(JSON.stringify(nextParams, null, 2));
    setResolvedClarificationFields((prev) => [
      ...prev,
      ...openQuestions.map((question) => question.field).filter((field) => !prev.includes(field)),
    ]);
    setClarificationAnswers({});
    setError("");
    return nextParams;
  }

  async function interpret() {
    setError(""); setResult(null); setPending(null);
    setBusy(true);
    try {
      const data = await api.post<{ suggestions: Suggestion[] }>("/api/automation/interpret", { instruction });
      setSuggestions(data.suggestions);
      setClarificationAnswers({});
      setResolvedClarificationFields([]);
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
    setClarificationAnswers({});
    setResolvedClarificationFields([]);
    setResult(null); setPending(null); setError("");
  }

  async function run() {
    setError(""); setResult(null); setPending(null);
    let params: any;
    if (needsDetails) {
      params = applyClarificationAnswers();
      if (!params) return;
    } else {
      params = parseParams();
    }
    setBusy(true);
    try {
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

  function renderClarificationInput(question: ClarifyingQuestion) {
    const value = clarificationAnswers[question.field] || "";
    if (question.input_type === "textarea") {
      return (
        <textarea
          className="clarify-input"
          value={value}
          placeholder={question.placeholder}
          onChange={(e) => updateClarificationAnswer(question.field, e.target.value)}
        />
      );
    }
    return (
      <input
        className="clarify-input"
        type={question.input_type === "datetime" ? "datetime-local" : "text"}
        value={value}
        placeholder={question.placeholder}
        onChange={(e) => updateClarificationAnswer(question.field, e.target.value)}
      />
    );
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

        {tool && openQuestions.length > 0 && (
          <div className="clarify-chat">
            <div className="assistant-bubble">
              <h3>I need a few details</h3>
              <p>
                I understood the action, but I do not want to use guessed values.
                Please answer these before I prepare the preview.
              </p>
              <div className="clarify-grid">
                {openQuestions.map((question) => (
                  <label key={question.field} className="clarify-field">
                    <span>{question.question}</span>
                    {renderClarificationInput(question)}
                  </label>
                ))}
              </div>
              <div className="row" style={{ marginTop: 12 }}>
                <button className="btn primary" disabled={busy} onClick={applyClarificationAnswers}>
                  Add details to request
                </button>
              </div>
            </div>
          </div>
        )}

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
                  {(s.clarification?.missing_fields?.length || 0) > 0 && <span className="pill exp">needs details</span>}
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
              {needsDetails
                ? "Answer the missing details above first. Then preview or run the action."
                : selectedNeedsApproval
                ? "This will only show a preview first. Nothing is changed until you approve the preview."
                : "Parameters (JSON). Read tools run immediately."}
            </p>
            <textarea
              style={{ width: "100%", minHeight: 120, fontFamily: "monospace" }}
              value={paramsText}
              onChange={(e) => setParamsText(e.target.value)}
            />
            <div className="row" style={{ marginTop: 12 }}>
              <button className="btn primary" disabled={busy || needsDetails} onClick={run}>
                {needsDetails ? "Answer details first" : selectedNeedsApproval ? "Preview action" : "Run"}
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
