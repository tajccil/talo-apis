import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth/useAuth";
import { speak, stopSpeaking, ttsSupported, useDictation } from "../voice";

const EXAMPLES = [
  "What do I have on my calendar today?",
  "Add a calendar event for tomorrow at 4 pm.",
  "Send an email to the team about the launch.",
  "Find my unread emails.",
  "What's the weather in Bengaluru?",
];

const GREETING =
  "Hi! Tell me what you'd like to automate — like \"what do I have today\", " +
  "\"add a calendar event\", or \"send an email\". I'll ask for anything missing, then show you " +
  "exactly what will run before anything happens.";

interface Question {
  field: string;
  fields?: string[];
  question: string;
  input_type: "text" | "textarea" | "email_list" | "email" | "datetime";
  placeholder?: string;
  suggestions?: string[];
}

// One backend turn of the requirement-collection flow.
interface CollectResponse {
  matched: boolean;
  message?: string;
  intent?: string;
  action?: string;
  tool?: string;
  function?: string;
  mode?: "read" | "write";
  collected?: Record<string, unknown>;
  connected?: boolean;
  complete?: boolean;
  missing_fields?: string[];
  questions?: Question[];
  payload?: Record<string, unknown>;
  state?: unknown;
}

// A single bubble in the visible transcript. `flow` carries the backend turn for
// interactive bubbles (collecting / confirm); only the last bubble is actionable.
type ChatMessage =
  | { role: "user"; kind: "text"; text: string }
  | { role: "assistant"; kind: "text"; text: string; tone?: "warn" | "err" }
  | { role: "assistant"; kind: "collecting"; flow: CollectResponse }
  | { role: "assistant"; kind: "confirm"; flow: CollectResponse; decided?: "run" | "cancel" }
  | { role: "assistant"; kind: "result"; text: string; result?: unknown };

const prettyIntent = (intent?: string) =>
  (intent || "").replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

const isEmpty = (o?: Record<string, unknown>) => !o || Object.keys(o).length === 0;

// A Google Calendar event start/end is { dateTime, timeZone } or { date } (all-day).
interface CalendarEvent {
  id?: string;
  summary?: string;
  start?: { dateTime?: string; date?: string };
  end?: { dateTime?: string; date?: string };
  location?: string;
  hangout_link?: string;
}

const eventsFrom = (result: unknown): CalendarEvent[] | null => {
  const events = (result as { events?: unknown })?.events;
  return Array.isArray(events) ? (events as CalendarEvent[]) : null;
};

const formatEventWhen = (e: CalendarEvent): string => {
  if (e.start?.date) return "All day";
  const iso = e.start?.dateTime;
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { weekday: "short", hour: "numeric", minute: "2-digit" });
};

// A plain-text rendering of an assistant bubble, for read-aloud (TTS).
function speakableText(m: ChatMessage): string {
  if (m.role !== "assistant") return "";
  switch (m.kind) {
    case "text":
      return m.text;
    case "collecting":
      return (m.flow.questions || []).map((q) => q.question).join(" ");
    case "confirm":
      return `Here's what will run: ${prettyIntent(m.flow.intent)}. Review the details, then tap Run to confirm, or Cancel.`;
    case "result": {
      const events = eventsFrom(m.result);
      if (events) {
        if (events.length === 0) return "Nothing on your calendar for that time.";
        const list = events
          .slice(0, 5)
          .map((e) => `${e.summary || "untitled"} at ${formatEventWhen(e)}`)
          .join("; ");
        return `${m.text} You have ${events.length} ${events.length === 1 ? "event" : "events"}: ${list}.`;
      }
      return m.text;
    }
  }
}

export default function AutomationChat() {
  const { user } = useAuth();

  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [flow, setFlow] = useState<CollectResponse | null>(null);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [speakOn, setSpeakOn] = useState(false);

  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const spokenRef = useRef(-1); // index of the last assistant bubble read aloud

  const push = (m: ChatMessage) => setMessages((prev) => [...prev, m]);

  // Speech-to-text: dictation drops the transcript into the composer; the user
  // reviews and taps send. Errors surface as a small assistant note.
  const dictation = useDictation(
    (text) => {
      setInput(text);
      inputRef.current?.focus();
    },
    (err) => {
      if (err === "not-allowed") {
        push({
          role: "assistant",
          kind: "text",
          tone: "warn",
          text: "I couldn't access the microphone. Check the browser's mic permission and try again.",
        });
      }
    },
  );

  // Read-aloud (TTS): speak each NEW assistant bubble while the toggle is on.
  useEffect(() => {
    if (!speakOn) return;
    const i = messages.length - 1;
    if (i <= spokenRef.current) return;
    const last = messages[i];
    if (!last || last.role !== "assistant") return;
    const text = speakableText(last);
    if (text) {
      speak(text);
      spokenRef.current = i;
    }
  }, [messages, speakOn]);

  function toggleSpeak() {
    setSpeakOn((on) => {
      const next = !on;
      if (next) spokenRef.current = messages.length - 1; // only speak future replies
      else stopSpeaking();
      return next;
    });
  }

  // Auto-grow the composer as the user types.
  useLayoutEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 140)}px`;
  }, [input]);

  // Keep the latest message in view, including while the typing indicator shows.
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, busy]);

  function newChat() {
    stopSpeaking();
    dictation.stop();
    spokenRef.current = -1;
    setMessages([]);
    setFlow(null);
    setInput("");
    setBusy(false);
  }

  // Send one user message. It's a reply when a flow is mid-collection, otherwise
  // it starts a fresh request. The backend echoes `state` we pass back each turn.
  async function send(textArg?: string) {
    const text = (textArg ?? input).trim();
    if (!text || busy) return;

    const collecting = flow && flow.matched && !flow.complete;
    push({ role: "user", kind: "text", text });
    setInput("");
    setBusy(true);

    try {
      const data = await api.post<CollectResponse>("/api/automation/collect", {
        message: text,
        state: collecting ? flow!.state : null,
      });

      if (!data.matched) {
        setFlow(null);
        push({ role: "assistant", kind: "text", tone: "warn", text: data.message || "I couldn't match that to an automation." });
      } else if (!data.complete) {
        setFlow(data);
        push({ role: "assistant", kind: "collecting", flow: data });
      } else {
        setFlow(data);
        push({ role: "assistant", kind: "confirm", flow: data });
      }
    } catch (e: any) {
      setFlow(null);
      push({
        role: "assistant",
        kind: "text",
        tone: "err",
        text: e?.payload?.message || e?.message || "Something went wrong.",
      });
    } finally {
      setBusy(false);
    }
  }

  // Run the action behind the latest confirm card (read = execute, write = approve).
  async function run(confirmFlow: CollectResponse, index: number) {
    if (busy) return;
    setBusy(true);
    setMessages((prev) =>
      prev.map((m, i) => (i === index && m.kind === "confirm" ? { ...m, decided: "run" as const } : m)),
    );
    try {
      const path = confirmFlow.mode === "write" ? "/api/automation/approve" : "/api/automation/execute";
      const data = await api.post<{ result?: unknown }>(path, {
        tool: confirmFlow.tool,
        params: confirmFlow.payload,
      });
      setFlow(null);
      push({
        role: "assistant",
        kind: "result",
        text: confirmFlow.mode === "write" ? "Done — the action was completed." : "Here's what I found.",
        result: data.result,
      });
    } catch (e: any) {
      push({
        role: "assistant",
        kind: "text",
        tone: "err",
        text: e?.payload?.message || e?.message || "The action could not be completed.",
      });
    } finally {
      setBusy(false);
    }
  }

  function cancel(index: number) {
    if (busy) return;
    setFlow(null);
    setMessages((prev) =>
      prev.map((m, i) => (i === index && m.kind === "confirm" ? { ...m, decided: "cancel" as const } : m)),
    );
    push({ role: "assistant", kind: "text", text: "Okay, cancelled. What else can I help with?" });
  }

  function onKey(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  }

  const lastIndex = messages.length - 1;

  return (
    <div className="chat">
      <div className="chat-topbar">
        <div className="brand">Google Automation Hub</div>
        <div className="row chat-actions">
          {ttsSupported && (
            <button
              className={`icon-btn ${speakOn ? "on" : ""}`}
              onClick={toggleSpeak}
              aria-pressed={speakOn}
              aria-label={speakOn ? "Turn off read-aloud" : "Turn on read-aloud"}
              title={speakOn ? "Read-aloud: on" : "Read-aloud: off"}
            >
              {speakOn ? "🔊" : "🔇"}
            </button>
          )}
          <button className="btn chat-new" onClick={newChat} disabled={busy && messages.length === 0}>
            New chat
          </button>
          <Link className="navlink" to="/dashboard">Dashboard</Link>
          <span className="muted email hide-sm">{user?.email}</span>
        </div>
      </div>

      <div className="chat-scroll">
        <div className="chat-col">
          {/* Greeting + starter prompts on an empty conversation. */}
          <div className="msg assistant">
            <div className="bubble">{GREETING}</div>
          </div>
          {messages.length === 0 && (
            <div className="starter">
              {EXAMPLES.map((ex) => (
                <button key={ex} type="button" className="chip" disabled={busy} onClick={() => send(ex)}>
                  {ex}
                </button>
              ))}
            </div>
          )}

          {messages.map((m, i) => {
            const isLast = i === lastIndex;
            if (m.role === "user") {
              return (
                <div key={i} className="msg user">
                  <div className="bubble">{m.text}</div>
                </div>
              );
            }
            return (
              <div key={i} className="msg assistant">
                <div className="bubble">
                  {m.kind === "text" && (
                    <span className={m.tone === "err" ? "tone-err" : m.tone === "warn" ? "tone-warn" : undefined}>
                      {m.text}
                    </span>
                  )}

                  {m.kind === "collecting" && (
                    <CollectingCard flow={m.flow} active={isLast && !busy} onPick={send} />
                  )}

                  {m.kind === "confirm" && (
                    <ConfirmCard
                      flow={m.flow}
                      decided={m.decided}
                      active={isLast && !busy && !m.decided}
                      onRun={() => run(m.flow, i)}
                      onCancel={() => cancel(i)}
                    />
                  )}

                  {m.kind === "result" && <ResultCard text={m.text} result={m.result} />}
                </div>
              </div>
            );
          })}

          {busy && (
            <div className="msg assistant">
              <div className="bubble typing" aria-label="Assistant is typing">
                <span /><span /><span />
              </div>
            </div>
          )}

          <div ref={bottomRef} />
        </div>
      </div>

      <div className="composer">
        <div className="composer-col">
          <textarea
            ref={inputRef}
            className="auto-grow"
            placeholder={dictation.listening ? "Listening…" : "Message — e.g. what do I have today"}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onKey}
            rows={1}
          />
          {dictation.supported && (
            <button
              className={`mic ${dictation.listening ? "on" : ""}`}
              aria-label={dictation.listening ? "Stop listening" : "Speak"}
              aria-pressed={dictation.listening}
              title={dictation.listening ? "Stop" : "Speak"}
              disabled={busy}
              onClick={() => (dictation.listening ? dictation.stop() : dictation.start())}
            >
              <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden>
                <path
                  fill="currentColor"
                  d="M12 14a3 3 0 0 0 3-3V6a3 3 0 1 0-6 0v5a3 3 0 0 0 3 3zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.92V21h2v-3.08A7 7 0 0 0 19 11h-2z"
                />
              </svg>
            </button>
          )}
          <button className="send" aria-label="Send" disabled={busy || !input.trim()} onClick={() => send()}>
            <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden>
              <path fill="currentColor" d="M3.4 20.4 21 12 3.4 3.6 3 10l12 2-12 2z" />
            </svg>
          </button>
        </div>
      </div>
    </div>
  );
}

function CollectingCard({
  flow,
  active,
  onPick,
}: {
  flow: CollectResponse;
  active: boolean;
  onPick: (text: string) => void;
}) {
  const chips = flow.questions?.[0]?.suggestions ?? [];
  return (
    <div className="turn">
      <div className="turn-head">
        <span className="tag">{prettyIntent(flow.intent)}</span>
      </div>

      {!isEmpty(flow.collected) && (
        <div className="collected">
          <span className="collected-label">So far:</span>
          {Object.entries(flow.collected!).map(([k, v]) => (
            <span key={k} className="kv">
              <b>{k}</b>: {Array.isArray(v) ? (v as unknown[]).join(", ") : String(v)}
            </span>
          ))}
        </div>
      )}

      <ul className="questions">
        {flow.questions?.map((q) => (
          <li key={q.field}>{q.question}</li>
        ))}
      </ul>

      {active && chips.length > 0 && (
        <div className="chip-row">
          {chips.map((c) => (
            <button key={c} type="button" className="chip" onClick={() => onPick(c)}>
              {c}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function ConfirmCard({
  flow,
  decided,
  active,
  onRun,
  onCancel,
}: {
  flow: CollectResponse;
  decided?: "run" | "cancel";
  active: boolean;
  onRun: () => void;
  onCancel: () => void;
}) {
  const needsConnect = flow.connected === false;
  return (
    <div className="turn">
      <div className="turn-head">
        <span className="tag">{flow.mode === "write" ? "Needs approval" : "Read-only"}</span>
      </div>
      <p className="muted small">Nothing has run yet. Review, then Run it.</p>

      <div className="kv-grid">
        <div className="kv-row"><span>Action</span><code>{prettyIntent(flow.intent)}</code></div>
        <div className="kv-row"><span>Tool</span><code>{flow.function || flow.tool}</code></div>
      </div>

      <div className="preview-block">
        <div className="preview-title">Details</div>
        <div className="preview"><pre className="json">{JSON.stringify(flow.payload, null, 2)}</pre></div>
      </div>

      {needsConnect && (
        <p className="warn-text">
          This needs a connected Google account.{" "}
          <Link className="navlink" to="/dashboard">Connect it first</Link>, then Run.
        </p>
      )}

      {decided === "cancel" ? (
        <p className="muted small decided">Cancelled.</p>
      ) : decided === "run" ? (
        <p className="muted small decided">Running…</p>
      ) : (
        <div className="row btn-row">
          <button className="btn primary" disabled={!active || needsConnect} onClick={onRun}>
            Run
          </button>
          <button className="btn" disabled={!active} onClick={onCancel}>
            Cancel
          </button>
        </div>
      )}
    </div>
  );
}

function ResultCard({ text, result }: { text: string; result?: unknown }) {
  const events = eventsFrom(result);
  return (
    <div className="turn">
      <div className="banner ok small">{text}</div>
      {events ? (
        events.length === 0 ? (
          <p className="muted small">Nothing on your calendar for that time.</p>
        ) : (
          <ul className="event-list">
            {events.map((e, i) => (
              <li key={e.id || i} className="event-row">
                <span className="event-when">{formatEventWhen(e)}</span>
                <span className="event-title">{e.summary || "(no title)"}</span>
                {e.location && <span className="event-loc">{e.location}</span>}
                {e.hangout_link && (
                  <a className="event-link" href={e.hangout_link} target="_blank" rel="noreferrer">
                    Join
                  </a>
                )}
              </li>
            ))}
          </ul>
        )
      ) : result !== undefined ? (
        <div className="preview"><pre className="json">{JSON.stringify(result, null, 2)}</pre></div>
      ) : null}
    </div>
  );
}
