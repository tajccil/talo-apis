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
  "\"add a calendar event\", or \"send an email\". I'll ask for anything missing, then run it " +
  "and show you what happened. Keep typing to refine the same request.";

// Attachments: what the backend /api/chat/attachments endpoint accepts.
const ATTACH_ACCEPT = "application/pdf,image/jpeg,image/png";
const ATTACH_MAX_BYTES = 10 * 1024 * 1024; // mirror CHAT_ATTACHMENT_MAX_BYTES

interface Attachment {
  attachment_id: string;
  filename: string | null;
  content_type: string;
  size_bytes: number;
  status: string;
}

const humanSize = (bytes: number) =>
  bytes < 1024 ? `${bytes} B`
  : bytes < 1024 * 1024 ? `${(bytes / 1024).toFixed(0)} KB`
  : `${(bytes / (1024 * 1024)).toFixed(1)} MB`;

interface Question {
  field: string;
  fields?: string[];
  question: string;
  input_type: "text" | "textarea" | "email_list" | "email" | "datetime";
  placeholder?: string;
  suggestions?: string[];
}

// A conversation summary for the left sidebar (GET /api/chat/conversations).
interface ConvSummary {
  conversation_id: string;
  title: string | null;
  updated_at?: string | null;
  message_count?: number;
}

// A stored message when reopening a conversation (GET /api/chat/conversations/:id).
interface StoredMessage {
  message_id: string;
  role: "user" | "assistant";
  kind?: string | null;
  text?: string | null;
  tool?: string | null;
  result?: unknown;
  attachments?: Attachment[];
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
  | { role: "user"; kind: "attachment"; attachment: Attachment }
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

const fmtDay = (d: Date) => d.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
const fmtTime = (d: Date) => d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });

// "on Friday, 10 July from 4:00 pm to 5:00 pm", from a payload's ISO strings.
function fmtWhen(startISO?: string, endISO?: string): string {
  if (!startISO) return "";
  const s = new Date(startISO);
  if (Number.isNaN(s.getTime())) return String(startISO);
  const e = endISO ? new Date(endISO) : null;
  if (!e || Number.isNaN(e.getTime())) return `on ${fmtDay(s)} at ${fmtTime(s)}`;
  if (e.toDateString() === s.toDateString()) {
    return `on ${fmtDay(s)} from ${fmtTime(s)} to ${fmtTime(e)}`;
  }
  return `from ${fmtDay(s)} at ${fmtTime(s)} to ${fmtDay(e)} at ${fmtTime(e)}`;
}

const quote = (s: unknown) => (s ? `“${s}”` : "(untitled)");
const toList = (to: unknown) => (Array.isArray(to) ? to.join(", ") : to ? String(to) : "");
const join = (xs: unknown) =>
  Array.isArray(xs) && xs.length
    ? xs.length === 1 ? String(xs[0]) : `${xs.slice(0, -1).join(", ")} and ${xs[xs.length - 1]}`
    : "";

// Fallback for when /approve returns no `summary` (the backend owns the wording
// so every client says the same thing). Built from the intent + compiled payload,
// so a raw JSON payload is never shown back to the user.
function describeAction(intent: string | undefined, payload?: Record<string, unknown>): string {
  const p = (payload || {}) as Record<string, any>;
  const when = fmtWhen(p.start, p.end);
  const whenSuffix = when ? ` ${when}` : "";
  switch (intent) {
    case "create_calendar_event": {
      const who = join(p.attendees);
      return `Added a calendar event ${quote(p.title)}${whenSuffix}${who ? ` with ${who}` : ""}.`;
    }
    case "create_meeting": {
      const who = join(p.attendees);
      return `Added a Google Meet ${quote(p.title)}${whenSuffix}${who ? ` with ${who}` : ""}.`;
    }
    case "create_reminder":
      return `Added a reminder ${quote(p.title)}${fmtWhen(p.start) ? ` ${fmtWhen(p.start)}` : ""}.`;
    case "send_email": {
      const to = toList(p.to);
      return `Sent your email${to ? ` to ${to}` : ""}${p.subject ? ` about ${quote(p.subject)}` : ""}.`;
    }
    case "create_draft": {
      const to = toList(p.to);
      return `Saved a draft${to ? ` to ${to}` : ""}${p.subject ? ` about ${quote(p.subject)}` : ""}.`;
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

  // Conversation history (ChatGPT-style): the left sidebar lists past chats and
  // the active one is persisted + reloaded via /api/chat/conversations.
  const [conversations, setConversations] = useState<ConvSummary[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(true);

  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const spokenRef = useRef(-1); // index of the last assistant bubble read aloud
  // The single result bubble for the current automation. When the user re-prompts
  // to refine, we drop this one and append the updated result so it "changes in
  // place" at the tail instead of stacking a new card each turn.
  const activeResultRef = useRef<ChatMessage | null>(null);
  // Mirror of conversationId for use inside async handlers (avoids stale closures
  // when a fresh conversation is created mid-send).
  const conversationIdRef = useRef<string | null>(null);

  const push = (m: ChatMessage) => setMessages((prev) => [...prev, m]);

  function setConvId(id: string | null) {
    conversationIdRef.current = id;
    setConversationId(id);
  }

  // --- conversation history helpers ---
  async function loadConversations() {
    try {
      const data = await api.get<{ conversations: ConvSummary[] }>("/api/chat/conversations");
      setConversations(data.conversations || []);
    } catch {
      /* sidebar is best-effort; ignore load failures */
    }
  }

  // Return the active conversation id, creating one on first use.
  async function ensureConversation(firstText?: string): Promise<string> {
    if (conversationIdRef.current) return conversationIdRef.current;
    const convo = await api.post<ConvSummary>(
      "/api/chat/conversations",
      firstText ? { title: firstText.slice(0, 80) } : {},
    );
    setConvId(convo.conversation_id);
    return convo.conversation_id;
  }

  // Persist one rendered bubble so the conversation can be reopened later.
  async function persistMessage(
    convId: string,
    body: {
      role: "user" | "assistant";
      kind?: string;
      text?: string;
      tool?: string;
      result?: unknown;
      attachment_ids?: string[];
    },
  ) {
    try {
      await api.post(`/api/chat/conversations/${convId}/messages`, body);
    } catch {
      /* persistence is best-effort; never block the chat on it */
    }
  }

  // Rebuild the visible transcript from stored messages when reopening a chat.
  function toUiMessages(stored: StoredMessage[]): ChatMessage[] {
    const out: ChatMessage[] = [];
    for (const m of stored) {
      if (m.role === "user") {
        for (const att of m.attachments || []) {
          out.push({ role: "user", kind: "attachment", attachment: att });
        }
        if (m.text) out.push({ role: "user", kind: "text", text: m.text });
      } else if (m.kind === "result") {
        out.push({ role: "assistant", kind: "result", text: m.text || "Here's what I found.", result: m.result });
      } else if (m.text) {
        out.push({ role: "assistant", kind: "text", text: m.text });
      }
    }
    return out;
  }

  async function openConversation(id: string) {
    stopSpeaking();
    dictation.stop();
    try {
      const data = await api.get<{ conversation: ConvSummary; messages: StoredMessage[] }>(
        `/api/chat/conversations/${id}`,
      );
      const ui = toUiMessages(data.messages || []);
      setConvId(id);
      setFlow(null);
      activeResultRef.current = null;
      spokenRef.current = ui.length - 1; // don't read reloaded history aloud
      setMessages(ui);
      if (window.matchMedia("(max-width: 720px)").matches) setSidebarOpen(false);
    } catch (e: any) {
      push({ role: "assistant", kind: "text", tone: "err",
             text: e?.payload?.message || "Couldn't open that conversation." });
    }
  }

  async function deleteConversation(id: string, e: React.MouseEvent) {
    e.stopPropagation(); // don't also open it
    try {
      await api.del(`/api/chat/conversations/${id}`);
    } catch {
      /* ignore */
    }
    if (conversationIdRef.current === id) newChat();
    void loadConversations();
  }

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
    setConvId(null); // next message starts a fresh conversation
    setMessages([]);
    setFlow(null);
    setInput("");
    setBusy(false);
  }

  // Load the conversation list once on mount so the sidebar is populated.
  useEffect(() => {
    void loadConversations();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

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

  // Upload a file to /api/chat/attachments (multipart). Shows the file as a user
  // bubble and the backend's stored-attachment metadata as an assistant reply.
  async function onAttach(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = ""; // allow re-selecting the same file
    if (!file || busy) return;

    if (!ATTACH_ACCEPT.split(",").includes(file.type)) {
      push({ role: "assistant", kind: "text", tone: "warn",
        text: "Only PDF, JPEG, and PNG files can be attached." });
      return;
    }
    if (file.size > ATTACH_MAX_BYTES) {
      push({ role: "assistant", kind: "text", tone: "warn",
        text: `That file is too large — the limit is ${ATTACH_MAX_BYTES / (1024 * 1024)}MB.` });
      return;
    }

    setBusy(true);
    try {
      const form = new FormData();
      form.append("file", file);
      const att = await api.postForm<Attachment>("/api/chat/attachments", form);
      push({ role: "user", kind: "attachment", attachment: att });
      const reply = `Got "${att.filename ?? file.name}" (${humanSize(att.size_bytes)}). Ask me anything about it — e.g. "what's in this?", "summarise it", or "what dates are in here?".`;
      push({ role: "assistant", kind: "text", text: reply });
      // Save the upload into the conversation so it reappears on reopen.
      try {
        const convId = await ensureConversation(att.filename ?? file.name);
        await persistMessage(convId, { role: "user", attachment_ids: [att.attachment_id] });
        void persistMessage(convId, { role: "assistant", kind: "text", text: reply });
        void loadConversations();
      } catch {
        /* best-effort */
      }
    } catch (err) {
      const msg = (err as { payload?: { message?: string } })?.payload?.message
        || "Upload failed. Please try again.";
      push({ role: "assistant", kind: "text", tone: "err", text: msg });
    } finally {
      setBusy(false);
    }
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

    // Ensure a conversation exists so the turn is saved and its history feeds
    // context; failure to create one must not block the chat.
    let convId: string | null = null;
    try {
      convId = await ensureConversation(text);
      void persistMessage(convId, { role: "user", kind: "text", text });
    } catch {
      convId = null;
    }

    try {
      const data = await api.post<CollectResponse>("/api/automation/collect", {
        message: text,
        state: carryState,
        conversation_id: convId, // per-conversation memory of previous turns
      });

      if (!data.matched) {
        // Not an automation: the backend classifies it as small talk (greeting,
        // thanks, "what can you do") or an off-topic ask, and always returns a
        // friendly reply — so render it as a normal bubble, not a warning.
        setFlow(null);
        activeResultRef.current = null;
        const reply = data.message || "I couldn't match that to an automation.";
        push({ role: "assistant", kind: "text", text: reply });
        if (convId) void persistMessage(convId, { role: "assistant", kind: "text", text: reply });
        return;
      }

      if (!data.complete) {
        setFlow(data);
        push({ role: "assistant", kind: "collecting", flow: data });
        const ask = data.ask || (data.questions || []).map((q) => q.question).join(" ");
        if (convId && ask) void persistMessage(convId, { role: "assistant", kind: "text", text: ask });
        return;
      }

      // Complete. A write needs a connected Google account before it can run.
      if (data.connected === false) {
        setFlow(data);
        const warn = "This needs a connected Google account — open the Dashboard to connect it, then try again.";
        push({ role: "assistant", kind: "text", tone: "warn", text: warn });
        if (convId) void persistMessage(convId, { role: "assistant", kind: "text", text: warn });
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
      const outcome = await api.post<{ result?: unknown; summary?: string }>(path, {
        tool: data.tool,
        // Several intents share one tool (a reminder is a calendar event), so the
        // backend needs the intent to describe what it did.
        intent: data.intent,
        params: data.payload,
      });
      // For reads, prefer a backend-provided plain-English summary (e.g. weather)
      // as the spoken/headline line so the user never sees a raw JSON dump.
      const readText = summaryFrom(outcome.result) || "Here's what I found.";
      const resultText = isWrite
        ? outcome.summary || describeAction(data.intent, data.payload)
        : readText;
      commitResult(
        {
          role: "assistant",
          kind: "result",
          text: resultText,
          // Writes show only the plain-language line; reads show their data.
          result: isWrite ? undefined : outcome.result,
        },
        refining,
      );
      if (convId) {
        void persistMessage(convId, {
          role: "assistant",
          kind: "result",
          text: resultText,
          tool: data.tool,
          result: isWrite ? undefined : (outcome.result as Record<string, unknown>),
        });
      }
    } catch (e: any) {
      push({
        role: "assistant",
        kind: "text",
        tone: "err",
        text: e?.payload?.message || e?.message || "Something went wrong.",
      });
    } finally {
      setBusy(false);
      void loadConversations(); // refresh titles/order (first message titles the chat)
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
    <div className={`chat-shell${sidebarOpen ? "" : " collapsed"}`}>
      <aside className="chat-sidebar" aria-label="Conversation history">
        <div className="sidebar-head">
          <button className="btn sidebar-new" onClick={newChat} title="Start a new chat">
            ＋ New chat
          </button>
          <button
            className="icon-btn"
            onClick={() => setSidebarOpen(false)}
            aria-label="Hide conversations"
            title="Hide conversations"
          >
            «
          </button>
        </div>
        <nav className="conv-list">
          {conversations.length === 0 && <p className="conv-empty">No conversations yet.</p>}
          {conversations.map((c) => (
            <div
              key={c.conversation_id}
              className={`conv-item ${c.conversation_id === conversationId ? "active" : ""}`}
              onClick={() => openConversation(c.conversation_id)}
              role="button"
              tabIndex={0}
              title={c.title || "New conversation"}
            >
              <span className="conv-title">{c.title || "New conversation"}</span>
              <button
                className="conv-del"
                aria-label="Delete conversation"
                title="Delete"
                onClick={(e) => deleteConversation(c.conversation_id, e)}
              >
                ×
              </button>
            </div>
          ))}
        </nav>
      </aside>

      <div className="chat">
        <div className="chat-topbar">
          <button
            className="icon-btn sidebar-toggle"
            onClick={() => setSidebarOpen((o) => !o)}
            aria-label="Toggle conversations"
            aria-pressed={sidebarOpen}
            title="Conversations"
          >
            ☰
          </button>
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
                  <div className="bubble">
                    {m.kind === "attachment" ? (
                      <span className="attach-chip">
                        <span className="attach-icon" aria-hidden>📎</span>
                        <span className="attach-name">{m.attachment.filename ?? "attachment"}</span>
                        <span className="attach-meta">{humanSize(m.attachment.size_bytes)}</span>
                      </span>
                    ) : (
                      m.text
                    )}
                  </div>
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
          <input
            ref={fileRef}
            type="file"
            accept={ATTACH_ACCEPT}
            style={{ display: "none" }}
            onChange={onAttach}
          />
          <button
            className="attach"
            aria-label="Attach a file"
            title="Attach a PDF or image"
            disabled={busy}
            onClick={() => fileRef.current?.click()}
          >
            <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden>
              <path
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                d="M21.44 11.05l-8.49 8.49a5 5 0 0 1-7.07-7.07l8.49-8.49a3 3 0 0 1 4.24 4.24l-8.49 8.49a1 1 0 0 1-1.41-1.41l7.78-7.78"
              />
            </svg>
          </button>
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
  // A sentence with no list under it — a completed write ("Added a Google Meet …")
  // or a summarised read (weather) — reads as a normal reply. The green banner is
  // only a heading for the calendar/email cards that follow it.
  const sentenceOnly = !events && !messages && (result === undefined || !!summary);
  return (
    <div className="turn">
      {sentenceOnly ? (
        <p className="result-text">{text}</p>
      ) : (
        <div className="banner ok small">{text}</div>
      )}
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
