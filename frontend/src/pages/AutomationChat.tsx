import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth/useAuth";
import { speak, stopSpeaking, ttsSupported, useDictation } from "../voice";
import {
  cachedLocation,
  locationErrorMessage,
  requestLocation,
  type LocationError,
  type UserLocation,
} from "../geolocation";

const EXAMPLES = [
  "What do I have on my calendar today?",
  "Add a calendar event for tomorrow at 4 pm.",
  "Send an email to the team about the launch.",
  "Find my unread emails.",
  "What's the weather in Bengaluru?",
];

const GREETING =
  "Hi! Tell me what you'd like to automate — like \"what do I have today\", " +
  "\"add a calendar event\", or \"send an email\". I'll ask for anything missing, then run it " +
  "and show you what happened. Keep typing to refine the same request.";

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
  // When unmatched: how the message was classified (greeting/thanks/…/offtopic).
  reply?: string;
  message?: string;
  intent?: string;
  action?: string;
  tool?: string;
  function?: string;
  mode?: "read" | "write";
  collected?: Record<string, unknown>;
  connected?: boolean;
  connector?: string;
  service_label?: string;
  complete?: boolean;
  missing_fields?: string[];
  questions?: Question[];
  ask?: string | null; // Gemini-phrased follow-up question (falls back to `questions`)
  payload?: Record<string, unknown>;
  state?: unknown;
}

// A single bubble in the visible transcript. `flow` carries the backend turn for
// the collecting bubble; only the last bubble is actionable.
type ChatMessage =
  | { role: "user"; kind: "text"; text: string }
  | { role: "assistant"; kind: "text"; text: string; tone?: "warn" | "err" }
  | { role: "assistant"; kind: "collecting"; flow: CollectResponse }
  | { role: "assistant"; kind: "result"; text: string; result?: unknown };

const prettyIntent = (intent?: string) =>
  (intent || "").replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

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

// A Gmail search/unread result: { query, count, messages: [...] }.
interface MailMessage {
  id?: string;
  from?: string;
  to?: string;
  subject?: string;
  snippet?: string;
  date?: string;
}

const messagesFrom = (result: unknown): MailMessage[] | null => {
  const messages = (result as { messages?: unknown })?.messages;
  return Array.isArray(messages) ? (messages as MailMessage[]) : null;
};

// A ready-to-display sentence some read tools return (e.g. weather), so the
// user sees plain English instead of a raw JSON blob.
const summaryFrom = (result: unknown): string | null => {
  const summary = (result as { summary?: unknown })?.summary;
  return typeof summary === "string" && summary.trim() ? summary : null;
};

// "Alice Doe <a@x.com>" -> "Alice Doe"; a bare address stays as-is.
const fromName = (from?: string): string => {
  if (!from) return "(unknown sender)";
  const m = from.match(/^\s*"?([^"<]*?)"?\s*<([^>]+)>\s*$/);
  return (m?.[1]?.trim() || m?.[2]?.trim() || from.trim());
};

// A short, locale-friendly date from an RFC-2822 email date header.
const fmtMailDate = (raw?: string): string => {
  if (!raw) return "";
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
};

// Human-readable "when" from a compiled payload's start/end ISO strings.
function fmtWhen(startISO?: string, endISO?: string): string {
  if (!startISO) return "";
  const s = new Date(startISO);
  if (Number.isNaN(s.getTime())) return String(startISO);
  const day = s.toLocaleDateString(undefined, { weekday: "long", month: "short", day: "numeric" });
  const st = s.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  if (endISO) {
    const e = new Date(endISO);
    if (!Number.isNaN(e.getTime())) {
      const et = e.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
      return `${day}, ${st}–${et}`;
    }
  }
  return `${day}, ${st}`;
}

const quote = (s: unknown) => (s ? `“${s}”` : "(untitled)");
const toList = (to: unknown) => (Array.isArray(to) ? to.join(", ") : to ? String(to) : "");

// Plain-language description of what a completed write action just did — built
// from the intent + compiled payload, so no raw JSON is ever shown.
function describeAction(intent: string | undefined, payload?: Record<string, unknown>): string {
  const p = (payload || {}) as Record<string, any>;
  const when = fmtWhen(p.start, p.end);
  const whenSuffix = when ? ` for ${when}` : "";
  switch (intent) {
    case "create_calendar_event":
      return `Created the calendar event ${quote(p.title)}${whenSuffix}.`;
    case "create_meeting": {
      const who = Array.isArray(p.attendees) && p.attendees.length ? ` with ${p.attendees.join(", ")}` : "";
      return `Set up the Google Meet ${quote(p.title)}${whenSuffix}${who}.`;
    }
    case "send_email": {
      const to = toList(p.to);
      return `Sent your email${to ? ` to ${to}` : ""}${p.subject ? ` — “${p.subject}”` : ""}.`;
    }
    case "create_draft": {
      const to = toList(p.to);
      return `Saved a draft${to ? ` to ${to}` : ""}${p.subject ? ` — “${p.subject}”` : ""}.`;
    }
    case "create_task":
      return `Added the task ${quote(p.title)}.`;
    case "create_contact":
      return `Saved ${p.given_name || "the contact"}${p.email ? ` (${p.email})` : ""} to your contacts.`;
    case "cancel_calendar_event":
      return `Cancelled ${quote(p.title)}.`;
    case "update_calendar_event":
      return `Updated ${quote(p.title)}${whenSuffix}.`;
    default:
      return `Done — ${prettyIntent(intent)}.`;
  }
}

// A plain-text rendering of an assistant bubble, for read-aloud (TTS).
function speakableText(m: ChatMessage): string {
  if (m.role !== "assistant") return "";
  switch (m.kind) {
    case "text":
      return m.text;
    case "collecting":
      return m.flow.ask || (m.flow.questions || []).map((q) => q.question).join(" ");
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
      const messages = messagesFrom(m.result);
      if (messages) {
        if (messages.length === 0) return "You have no matching emails.";
        const list = messages
          .slice(0, 5)
          .map((e) => `${e.subject || "no subject"} from ${fromName(e.from)}`)
          .join("; ");
        return `${m.text} You have ${messages.length} ${messages.length === 1 ? "email" : "emails"}: ${list}.`;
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
  // The single result bubble for the current automation. When the user re-prompts
  // to refine, we drop this one and append the updated result so it "changes in
  // place" at the tail instead of stacking a new card each turn.
  const activeResultRef = useRef<ChatMessage | null>(null);

  const push = (m: ChatMessage) => setMessages((prev) => [...prev, m]);

  // Speech-to-text: interim words stream into the composer so the user sees what
  // was heard, then the final transcript auto-sends — no need to tap send.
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
    (finalText) => {
      // Final transcript ready → send it straight away (voice = hands-free).
      void send(finalText);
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
    activeResultRef.current = null;
    setMessages([]);
    setFlow(null);
    setInput("");
    setBusy(false);
  }

  // Append the result, or — when refining an already-run automation — replace the
  // previous result bubble so a single, evolving result stays at the tail.
  function commitResult(msg: ChatMessage, refining: boolean) {
    setMessages((prev) => {
      const base = refining && activeResultRef.current
        ? prev.filter((m) => m !== activeResultRef.current)
        : prev;
      activeResultRef.current = msg;
      return [...base, msg];
    });
  }

  // Send one user message. It continues/refines the current request when a flow is
  // active (the backend merges it into the same collected state), otherwise starts
  // fresh. Once the request is complete it runs immediately — no approval step.
  async function send(textArg?: string) {
    const text = (textArg ?? input).trim();
    if (!text || busy) return;

    const prevFlow = flow;
    const carryState = prevFlow && prevFlow.matched ? prevFlow.state : null;
    push({ role: "user", kind: "text", text });
    setInput("");
    setBusy(true);

    const runCollect = (loc: UserLocation | null) =>
      api.post<CollectResponse>("/api/automation/collect", {
        message: text,
        state: carryState,
        user_location: loc ? { lat: loc.lat, lng: loc.lng, accuracy: loc.accuracy } : undefined,
      });

    try {
      // Send a recent fix if we already have one; otherwise ask only when the
      // backend says the query actually needs "here" (below).
      let data = await runCollect(cachedLocation());

      // The query referenced the user's location and we have none yet: trigger
      // the browser permission prompt, then retry the same message with coords.
      if (!data.matched && data.reply === "needs_location") {
        try {
          const loc = await requestLocation();
          data = await runCollect(loc);
        } catch (geoErr) {
          push({
            role: "assistant",
            kind: "text",
            tone: "warn",
            text: locationErrorMessage(geoErr as LocationError),
          });
          return;
        }
      }

      if (!data.matched) {
        // Not an automation: the backend classifies it as small talk (greeting,
        // thanks, "what can you do") or an off-topic ask, and always returns a
        // friendly reply — so render it as a normal bubble, not a warning.
        setFlow(null);
        activeResultRef.current = null;
        push({ role: "assistant", kind: "text", text: data.message || "I couldn't match that to an automation." });
        return;
      }

      if (!data.complete) {
        setFlow(data);
        push({ role: "assistant", kind: "collecting", flow: data });
        return;
      }

      // Complete, but the service this maps to isn't connected yet.
      if (data.connected === false) {
        setFlow(data);
        const service = data.service_label || "account";
        push({
          role: "assistant",
          kind: "text",
          tone: "warn",
          text: `This needs ${service} connected — open the Dashboard to connect it, then try again.`,
        });
        return;
      }

      // Auto-run immediately: read via /execute, write via /approve.
      setFlow(data);
      // Replace the previous result in place only when this turn refines the SAME
      // request; a new/different intent gets its own result bubble.
      const refining = !!(
        prevFlow && prevFlow.matched && prevFlow.complete && data.intent === prevFlow.intent
      );
      const isWrite = data.mode === "write";
      const path = isWrite ? "/api/automation/approve" : "/api/automation/execute";
      const outcome = await api.post<{ result?: unknown }>(path, {
        tool: data.tool,
        params: data.payload,
      });
      // For reads, prefer a backend-provided plain-English summary (e.g. weather)
      // as the spoken/headline line so the user never sees a raw JSON dump.
      const readText = summaryFrom(outcome.result) || "Here's what I found.";
      commitResult(
        {
          role: "assistant",
          kind: "result",
          text: isWrite ? describeAction(data.intent, data.payload) : readText,
          // Writes show only the plain-language line; reads show their data.
          result: isWrite ? undefined : outcome.result,
        },
        refining,
      );
    } catch (e: any) {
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
  // Prefer Gemini's natural phrasing; fall back to the deterministic questions.
  const ask = flow.ask || (flow.questions || []).map((q) => q.question).join(" ");
  return (
    <div className="turn">
      <p className="ask">{ask}</p>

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

function ResultCard({ text, result }: { text: string; result?: unknown }) {
  const events = eventsFrom(result);
  const messages = messagesFrom(result);
  const summary = summaryFrom(result);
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
      ) : messages ? (
        messages.length === 0 ? (
          <p className="muted small">No emails matched.</p>
        ) : (
          <ul className="email-list">
            {messages.map((mail, i) => (
              <li key={mail.id || i} className="email-row">
                <div className="email-line">
                  <span className="email-from">{fromName(mail.from)}</span>
                  <span className="email-date">{fmtMailDate(mail.date)}</span>
                </div>
                <div className="email-subject">{mail.subject || "(no subject)"}</div>
                {mail.snippet && <div className="email-snippet">{mail.snippet}</div>}
              </li>
            ))}
          </ul>
        )
      ) : summary ? (
        // The headline banner already shows this plain-English summary; just
        // suppress the raw JSON dump for summarised reads (e.g. weather).
        null
      ) : result !== undefined ? (
        <div className="preview"><pre className="json">{JSON.stringify(result, null, 2)}</pre></div>
      ) : null}
    </div>
  );
}
