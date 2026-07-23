import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth/useAuth";
import ChatSidebar from "../components/ChatSidebar";
import MemoryPanel from "../components/MemoryPanel";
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
  "Find my unread emails.",
  "What's Rizwan's number?",
  "What's the weather in Bengaluru?",
];

const GREETING =
  "Hi! Tell me what you'd like to automate — like \"what do I have today\", " +
  "\"add a calendar event\", or \"show unread emails\". I'll ask for anything missing, then run it " +
  "and show you what happened. Keep typing to refine the same request.";

// Remember the automation conversation across reloads/restarts so uploaded files
// (stored on the server) can be fetched back and shown again.
const CONV_KEY = "automation_conversation_id";

// Attachments: what the backend /api/chat/attachments endpoint accepts.
const ATTACH_ACCEPT = "application/pdf,image/jpeg,image/png";
const ATTACH_MAX_BYTES = 10 * 1024 * 1024; // mirror CHAT_ATTACHMENT_MAX_BYTES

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

// One selectable event card in an `event_selection` disambiguation payload —
// the shape the Event Resolution Engine (backend) emits when a cancel/update
// matches several real calendar events and the user must pick one.
interface EventCard {
  event_id: string;
  title: string;
  date?: string;
  time?: string;
  organizer?: string | null;
  attendees?: string[];
  location?: string | null;
  meeting_link?: string | null;
}

interface EventSelection {
  type: "event_selection";
  action: string;
  message: string;
  events: EventCard[];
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
  // Backend-owned execution (a connected write runs server-side in one turn):
  // `executed` is true on success (with `summary`/`success`), false on a handled
  // execute error (with `message`); absent for reads and unconnected previews.
  executed?: boolean;
  summary?: string;
  success?: Record<string, unknown>;
  // Structured read payload some inline answers carry (e.g. { contacts, display:
  // "contact_list" } for contact list/search) so the client can render cards.
  result?: unknown;
  state?: unknown;
  // Present when a cancel/update matched several events: the tappable cards the
  // user chooses from (rendered by CollectingCard, resolved via pickEvent).
  event_selection?: EventSelection;
  // Destination-aware travel: Places candidates to confirm / pick.
  places?: MapPlace[];
  // Set when the message referred to a file the user uploaded in this conversation.
  referenced_attachment?: { attachment_id: string; filename?: string; content_type?: string } | null;
  // Set on a memory/retrieval-informed reply (reply: "context_reply") — which
  // past conversations were actually pulled in as context for this answer.
  retrieved_context?: { conversation_id: string; title?: string; score?: number }[];
  // Contextual follow-up prompts the user can tap to keep going (tool-matched
  // turns and free-form prose replies both carry these; may be absent/empty).
  suggestions?: string[];
}

// An uploaded file, as returned by POST /api/chat/attachments.
interface Attachment {
  attachment_id: string;
  filename?: string;
  content_type?: string;
  size_bytes?: number;
  status?: string;
}

// One task inside a multi-task orchestration run (POST /api/automation/orchestrate).
interface OrchTask {
  id: string;
  summary: string;
  tool: string | null;
  depends_on: string[];
  status: "pending" | "running" | "done" | "failed" | "skipped" | "awaiting_confirmation" | "awaiting_input";
  result?: unknown;
  error?: string | null;
  sensitive: boolean;
  // Present only while awaiting_input: the missing detail(s) to ask for.
  questions?: { field: string | null; question: string }[];
  ask?: string | null;
}

interface OrchRun {
  run_id: string;
  conversation_id: string | null;
  message: string;
  status: "planning" | "running" | "awaiting_confirmation" | "awaiting_input" | "done";
  tasks: OrchTask[];
}

// A single bubble in the visible transcript. `flow` carries the backend turn for
// the collecting bubble; only the last bubble is actionable.
type ChatMessage =
  | { role: "user"; kind: "text"; text: string; attachments?: Attachment[] }
  | {
      role: "assistant"; kind: "text"; text: string; tone?: "warn" | "err";
      retrievedContext?: { conversation_id: string; title?: string; score?: number }[];
      suggestions?: string[];
    }
  | { role: "assistant"; kind: "collecting"; flow: CollectResponse }
  | { role: "assistant"; kind: "result"; text: string; result?: unknown; suggestions?: string[] }
  | { role: "assistant"; kind: "progress"; runId: string; run: OrchRun };

// A message dict as returned by GET /api/chat/conversations/:id/messages.
interface StoredMessage {
  role: "user" | "assistant";
  kind?: string | null;
  text?: string | null;
  tool?: string | null;
  result?: unknown;
  attachments?: Attachment[];
}

// One SSE frame from POST /api/automation/chat/stream: `event: <name>` +
// `data: <json>` separated by a blank line. Parses directly off the raw
// response stream (no EventSource — it can't send a POST body/JSON headers).
async function* parseSSE(body: ReadableStream<Uint8Array>): AsyncGenerator<{ event: string; data: any }> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let idx: number;
    while ((idx = buf.indexOf("\n\n")) !== -1) {
      const frame = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      let eventName = "message";
      let dataLine: string | null = null;
      for (const line of frame.split("\n")) {
        if (line.startsWith("event:")) eventName = line.slice(6).trim();
        else if (line.startsWith("data:")) dataLine = line.slice(5).trim();
      }
      if (dataLine !== null) {
        try {
          yield { event: eventName, data: JSON.parse(dataLine) };
        } catch {
          /* malformed frame — skip rather than crash the stream */
        }
      }
    }
  }
}

// Map a persisted row back onto the render union, for history replay.
function fromStored(m: StoredMessage): ChatMessage {
  if (m.role === "user") {
    return { role: "user", kind: "text", text: m.text || "", attachments: m.attachments?.length ? m.attachments : undefined };
  }
  if (m.kind === "result") {
    return { role: "assistant", kind: "result", text: m.text || "", result: m.result ?? undefined };
  }
  // A pending question (an unanswered "Google or Microsoft?" or an in-progress
  // slot-filling ask) carries its full CollectResponse on `result` so
  // loadConversation can restore `flow` from it — see applyCollectResult's
  // persistMessage calls for "clarify_provider" and the `!data.complete` case.
  if (m.kind === "collecting" && m.result) {
    return { role: "assistant", kind: "collecting", flow: m.result as CollectResponse };
  }
  // A context-aware reply's retrieval debug info is stored on `result` itself
  // (see collect_service._persist_assistant_turn) — restore it on reload so
  // the reference chip still shows after a refresh, not just live.
  const stored = m.result as { retrieved_context?: any[]; suggestions?: string[] } | undefined;
  const retrievedContext = stored?.retrieved_context;
  const suggestions = stored?.suggestions;
  return {
    role: "assistant", kind: "text", text: m.text || "",
    retrievedContext: retrievedContext?.length ? retrievedContext : undefined,
    suggestions: suggestions?.length ? suggestions : undefined,
  };
}

const prettyIntent = (intent?: string) =>
  (intent || "").replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

// The browser's IANA zone, so the backend judges "today"/"10pm"/past-time
// against the user's actual clock instead of a single server-wide default
// (previously hardcoded, which could reject or accept a time wrongly for
// anyone outside that one timezone).
const browserTimeZone = (): string | undefined => {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
  } catch {
    return undefined;
  }
};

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

// A broad "what are my mails" listing (see gmail_query.is_broad_mail_listing
// backend-side) is tagged `display: "mail_list"` and trimmed to {from,subject}
// only -- shown as a clean structured list (MailListView) instead of the
// usual truncated prose sentence.
const isMailList = (result: unknown): boolean =>
  (result as { display?: unknown })?.display === "mail_list";

// A contacts list/search result: { contacts: [{name, email, phone}], count,
// query?, display: "contact_list" }. Rendered as structured cards (name + email
// + phone) rather than the generic "Here's what I found." sentence.
interface Contact {
  name?: string;
  email?: string;
  phone?: string | null;
}

const contactsFrom = (result: unknown): Contact[] | null => {
  const r = result as { contacts?: unknown; display?: unknown } | undefined;
  if (!r || typeof r !== "object") return null;
  if (r.display !== "contact_list" && !Array.isArray(r.contacts)) return null;
  return Array.isArray(r.contacts) ? (r.contacts as Contact[]) : [];
};

const isContactList = (result: unknown): boolean =>
  (result as { display?: unknown })?.display === "contact_list";

// One-line headline for a contacts result that has no backend `summary`/`message`
// (e.g. the client-driven /execute search path), so the bubble reads naturally.
const contactsHeadlineFrom = (result: unknown): string | null => {
  const contacts = contactsFrom(result);
  if (!contacts) return null;
  const query = (result as { query?: unknown })?.query;
  const q = typeof query === "string" && query.trim() ? ` matching "${query}"` : "";
  if (contacts.length === 0) {
    return q ? `I couldn't find a contact${q}.` : "You don't have any contacts.";
  }
  return q
    ? `Found ${contacts.length} contact${contacts.length === 1 ? "" : "s"}${q}.`
    : `You have ${contacts.length} contact${contacts.length === 1 ? "" : "s"}.`;
};

// A ready-to-display sentence some read tools return (e.g. weather), so the
// user sees plain English instead of a raw JSON blob.
const summaryFrom = (result: unknown): string | null => {
  const summary = (result as { summary?: unknown })?.summary;
  return typeof summary === "string" && summary.trim() ? summary : null;
};

// maps_search_places: { query, count, places: [{ place_id, name, address, rating }] }.
interface MapPlace {
  place_id?: string;
  name?: string;
  address?: string;
  rating?: number;
}

const placesFrom = (result: unknown): MapPlace[] | null => {
  const places = (result as { places?: unknown })?.places;
  return Array.isArray(places) ? (places as MapPlace[]) : null;
};

// maps_get_directions: { origin, destination, distance_km, duration_text, static_map_path, stops? }.
interface Directions {
  origin?: string;
  destination?: string;
  distance_km?: number;
  duration_text?: string;
  traffic_aware?: boolean;
  stops?: string[];
  static_map_path?: string;
}

const directionsFrom = (result: unknown): Directions | null => {
  const r = result as Directions | undefined;
  if (!r || typeof r !== "object") return null;
  return r.distance_km !== undefined || r.duration_text !== undefined ? r : null;
};

// maps_reverse_geocode: { location, address, place_id, found }. Modeled as its
// own shape (not just a string) because `found: false` — a real, valid answer
// ("nothing there") — has no address string, and must still render as a plain
// sentence rather than falling through to a raw JSON dump.
interface ReverseGeocode {
  found: boolean;
  address: string | null;
}

const reverseGeocodeFrom = (result: unknown): ReverseGeocode | null => {
  const r = result as { address?: unknown; found?: unknown } | undefined;
  if (!r || typeof r !== "object" || !("found" in r)) return null;
  return { found: !!r.found, address: typeof r.address === "string" ? r.address : null };
};

// A one-line headline for map read results that carry no backend `summary`
// string (unlike weather, the maps connectors return structured data only).
const mapsHeadlineFrom = (result: unknown): string | null => {
  const places = placesFrom(result);
  if (places) {
    const query = (result as { query?: unknown })?.query;
    const q = typeof query === "string" && query.trim() ? ` for "${query}"` : "";
    return places.length
      ? `Found ${places.length} place${places.length === 1 ? "" : "s"}${q}.`
      : `No places found${q}.`;
  }
  const directions = directionsFrom(result);
  if (directions) {
    const bits = [
      directions.distance_km !== undefined ? `${directions.distance_km} km` : null,
      directions.duration_text || null,
    ].filter(Boolean);
    const from = directions.origin || "origin";
    const to = directions.destination || "destination";
    return `${from} to ${to}${bits.length ? ` — ${bits.join(", ")}` : ""}.`;
  }
  const geocode = reverseGeocodeFrom(result);
  if (geocode) {
    return geocode.found && geocode.address
      ? `You're near ${geocode.address}.`
      : "I couldn't find an address for that location.";
  }
  return null;
};

// A calendar/mail/places read normally becomes a bordered list (see
// eventsFrom/messagesFrom/placesFrom). This turns the same data into one
// plain sentence instead, so the reply reads like a normal chat message
// rather than a boxed card — checked before summaryFrom/mapsHeadlineFrom so
// weather/geocode (which have no list shape) keep using those unchanged.
const sentenceFromResult = (result: unknown): string | null => {
  const events = eventsFrom(result);
  if (events) {
    if (events.length === 0) return "Nothing on your calendar for that.";
    if (events.length === 1) {
      const e = events[0];
      const when = formatEventWhen(e);
      return `You have ${e.summary || "an event"}${when ? ` at ${when}` : ""}.`;
    }
    const titles = events.map((e) => {
      const when = formatEventWhen(e);
      return `${e.summary || "an event"}${when ? ` at ${when}` : ""}`;
    });
    return `You have ${events.length} things: ${join(titles)}.`;
  }
  const messages = messagesFrom(result);
  if (messages) {
    if (messages.length === 0) {
      const query = (result as { query?: unknown })?.query;
      const q = typeof query === "string" && query.trim() && query.trim() !== "in:inbox"
        ? ` for "${query}"` : "";
      return `No emails matched${q}.`;
    }
    if (messages.length === 1) {
      const m = messages[0];
      return `You have an email from ${fromName(m.from)}: ${m.subject || "(no subject)"}.`;
    }
    const shown = messages.slice(0, 5).map((m) => `${m.subject || "(no subject)"} from ${fromName(m.from)}`);
    const more = messages.length > 5 ? `, and ${messages.length - 5} more` : "";
    return `You have ${messages.length} emails: ${join(shown)}${more}.`;
  }
  const places = placesFrom(result);
  if (places) {
    if (places.length === 0) return "No places found.";
    const names = places.slice(0, 5).map((p) => p.name || "Unnamed place");
    const more = places.length > 5 ? `, and ${places.length - 5} more` : "";
    return `Found ${places.length} place${places.length === 1 ? "" : "s"}: ${join(names)}${more}.`;
  }
  return null;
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
    // m.text is already a full natural sentence for both reads (sentenceFromResult)
    // and writes (the backend's own summary) — nothing to append.
    case "result":
      return m.text;
    case "progress": {
      const done = m.run.tasks.filter((t) => t.status === "done").length;
      return `${done} of ${m.run.tasks.length} steps done.`;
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
  // Attachments live on a chat conversation (created lazily on first upload) so
  // the automation flow can resolve "the file/photo I uploaded" by conversation.
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [uploading, setUploading] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [memoryPanelOpen, setMemoryPanelOpen] = useState(false);
  // Bumped whenever a conversation is created/renamed so the sidebar re-fetches.
  const [sidebarRefreshKey, setSidebarRefreshKey] = useState(0);
  // A run paused for a missing detail (e.g. a Meet's invitee): the next typed
  // message answers THAT task rather than starting a new request.
  const [awaitingInput, setAwaitingInput] = useState<{ runId: string; taskId: string } | null>(null);

  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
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

  // Restore the previous conversation on load — its messages (so a browser
  // refresh doesn't just show an empty composer) and its uploaded files (which
  // persist on the server independently of the in-memory transcript).
  useEffect(() => {
    let stored: string | null = null;
    let cancelled = false;
    try {
      stored = localStorage.getItem(CONV_KEY);
    } catch {
      stored = null;
    }
    if (!stored) return;
    setConversationId(stored);
    api
      .get<{ messages: StoredMessage[] }>(`/api/chat/conversations/${stored}/messages`)
      .then((data) => {
        if (cancelled) return;
        // Never clobber an in-flight turn: StrictMode remount + a late GET can
        // wipe the live streamed assistant bubble (the classic "refresh to see
        // it" bug). Only restore when the UI is idle and not behind the live transcript.
        setBusy((isBusy) => {
          if (isBusy) {
            console.info("[Frontend] Skipping stale message restore while busy");
            return isBusy;
          }
          const restored = (data.messages || []).map(fromStored);
          setMessages((prev) => {
            if (prev.length > restored.length) {
              console.info("[Frontend] Keeping live transcript over stale restore", {
                live: prev.length, restored: restored.length,
              });
              return prev;
            }
            console.info("[Frontend] Conversation refreshed from database", {
              count: restored.length,
            });
            return restored;
          });
          const last = restored[restored.length - 1];
          setFlow(last && last.role === "assistant" && last.kind === "collecting" ? last.flow : null);
          return isBusy;
        });
      })
      .catch((err: any) => {
        // The conversation no longer exists (e.g. it was deleted) — drop the stale id.
        if (err?.status === 404) {
          try {
            localStorage.removeItem(CONV_KEY);
          } catch {
            /* ignore */
          }
          setConversationId(null);
        }
      });
    api
      .get<{ attachments: Attachment[] }>(`/api/chat/conversations/${stored}/attachments`)
      .then((data) => {
        if (!cancelled) setAttachments(data.attachments || []);
      })
      .catch(() => {
        /* best-effort: the messages fetch above already handles a deleted conversation */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  function newChat() {
    stopSpeaking();
    dictation.stop();
    spokenRef.current = -1;
    activeResultRef.current = null;
    setMessages([]);
    setFlow(null);
    setInput("");
    setBusy(false);
    setConversationId(null);
    setAttachments([]);
    setUploading(false);
    setSidebarOpen(false);
    // Without this, a run paused on a missing detail (awaiting_input) from the
    // PREVIOUS conversation kept swallowing every message typed into the new
    // one as an answer to that old, unrelated question — "New chat" looked
    // fresh but silently stayed stuck.
    setAwaitingInput(null);
    // Start a fresh conversation next time; previously uploaded files stay stored
    // on the server under the old conversation, they're just no longer shown here.
    try {
      localStorage.removeItem(CONV_KEY);
    } catch {
      /* ignore */
    }
  }

  // Load a past conversation's full history from the sidebar — replays every
  // turn (including attachments and result cards) exactly as it was persisted.
  async function loadConversation(id: string) {
    if (id === conversationId) {
      setSidebarOpen(false);
      return;
    }
    stopSpeaking();
    dictation.stop();
    spokenRef.current = -1;
    activeResultRef.current = null;
    setFlow(null);
    setInput("");
    setAttachments([]);
    setSidebarOpen(false);
    // A run paused on a missing detail belongs to whatever conversation was
    // active before this switch — carrying it over would misroute the first
    // message typed here as an answer to that other conversation's question.
    // Orchestration run state isn't fetched here, so there's nothing to
    // restore it from; clearing is the only safe default (same as `flow`
    // above for a last message that isn't itself a pending question).
    setAwaitingInput(null);
    try {
      const data = await api.get<{ messages: StoredMessage[] }>(`/api/chat/conversations/${id}/messages`);
      const restored = (data.messages || []).map(fromStored);
      setMessages(restored);
      // A pending "collecting" question (clarify_provider or an in-progress
      // slot-filling ask) survives the switch instead of being silently reset —
      // only meaningful when it's the LAST message (nothing else pushes ahead
      // of an unanswered question).
      const last = restored[restored.length - 1];
      setFlow(last && last.role === "assistant" && last.kind === "collecting" ? last.flow : null);
      setConversationId(id);
      try {
        localStorage.setItem(CONV_KEY, id);
      } catch {
        /* ignore */
      }
    } catch (err: any) {
      push({
        role: "assistant",
        kind: "text",
        tone: "err",
        text: err?.payload?.message || "Couldn't load that conversation.",
      });
    }
  }

  // Lazily create the backing conversation so uploads have something to hang off,
  // and remember it so a reload/restart can fetch the same files back. No title is
  // sent — the backend derives one from the first user message, so the sidebar
  // shows something meaningful instead of a generic label.
  async function ensureConversation(): Promise<string> {
    if (conversationId) return conversationId;
    const convo = await api.post<{ conversation_id: string }>("/api/chat/conversations", {});
    setConversationId(convo.conversation_id);
    try {
      localStorage.setItem(CONV_KEY, convo.conversation_id);
    } catch {
      // localStorage unavailable (private mode) — fine, just no cross-reload restore.
    }
    return convo.conversation_id;
  }

  // Upload the chosen files (PDF/PNG/JPEG) and show each as a chip. Files are
  // linked to this conversation so the assistant can reference "the file/photo
  // I uploaded" in a later message.
  async function onPickFiles(e: React.ChangeEvent<HTMLInputElement>) {
    const files = Array.from(e.target.files || []);
    e.target.value = ""; // let the user re-pick the same file later
    if (!files.length || uploading) return;

    // Validate client-side against what the backend actually accepts, so a
    // rejected file never even starts an upload request.
    const accepted: File[] = [];
    for (const file of files) {
      if (!ATTACH_ACCEPT.split(",").includes(file.type)) {
        push({ role: "assistant", kind: "text", tone: "warn",
          text: `"${file.name}" isn't a supported file — only PDF, JPEG, and PNG can be attached.` });
        continue;
      }
      if (file.size > ATTACH_MAX_BYTES) {
        push({ role: "assistant", kind: "text", tone: "warn",
          text: `"${file.name}" (${humanSize(file.size)}) is too large — the limit is ${humanSize(ATTACH_MAX_BYTES)}.` });
        continue;
      }
      accepted.push(file);
    }
    if (!accepted.length) return;

    setUploading(true);
    try {
      const cid = await ensureConversation();
      for (const file of accepted) {
        const form = new FormData();
        form.append("file", file);
        form.append("conversation_id", cid);
        try {
          const att = await api.upload<Attachment>("/api/chat/attachments", form);
          setAttachments((prev) => [...prev, att]);
        } catch (err: any) {
          push({
            role: "assistant",
            kind: "text",
            tone: "warn",
            text: err?.payload?.message || `Couldn't upload ${file.name}.`,
          });
        }
      }
    } catch (err: any) {
      push({
        role: "assistant",
        kind: "text",
        tone: "err",
        text: err?.payload?.message || "Couldn't start an upload. Please try again.",
      });
    } finally {
      setUploading(false);
    }
  }

  // Remove the chip AND delete the stored file/row, so it doesn't reappear when
  // the conversation's attachments are restored on the next load.
  function removeAttachment(id: string) {
    setAttachments((prev) => prev.filter((a) => a.attachment_id !== id));
    api.del(`/api/chat/attachments/${id}`).catch(() => {
      /* best-effort: the chip is already gone from the UI */
    });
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

  // Persist one turn to the conversation's durable history (best-effort: a
  // failure here must never break the live chat, it only means this turn won't
  // show up on reload/sidebar-replay and won't feed later context).
  function persistMessage(
    cid: string,
    role: "user" | "assistant",
    fields: { kind?: string; text?: string; tool?: string; result?: unknown; attachment_ids?: string[] },
  ) {
    api.post(`/api/chat/conversations/${cid}/messages`, { role, ...fields }).catch(() => {
      /* best-effort */
    });
  }

  // Stream one turn via the SSE chat endpoint. Structured/tool-routing results
  // (slot-filling questions, a completed payload) arrive as one `done` event —
  // identical JSON to what /api/automation/collect already returns, so the
  // caller can hand it straight to applyCollectResult(). Free-form prose
  // (a vision answer or smalltalk) streams incrementally: a placeholder
  // assistant bubble is created on the first "meta" event and grown in place
  // as "chunk" events arrive, so by the time "done" fires the bubble already
  // shows the final text. The backend persists both the user's and the
  // assistant's message for this turn itself (a deliberate departure from the
  // rest of this page, which still persists client-side — see persistMessage).
  async function streamCollect(body: {
    message: string;
    state?: unknown;
    conversation_id?: string;
    attachment_ids?: string[];
    user_location?: { lat: number; lng: number; accuracy?: number };
    timezone?: string;
  }): Promise<{ data: CollectResponse; hasBubble: boolean; persisted: boolean }> {
    let res: Response;
    try {
      res = await fetch("/api/automation/chat/stream", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ timezone: browserTimeZone(), ...body }),
      });
    } catch {
      throw Object.assign(new Error("Backend is not reachable. Is Flask running on port 5000?"), {
        status: 0,
        payload: { error: "backend_unreachable" },
      });
    }
    if (!res.ok || !res.body) {
      const text = await res.text().catch(() => "");
      let payload: any = {};
      try {
        payload = text ? JSON.parse(text) : {};
      } catch {
        /* non-JSON error body */
      }
      throw Object.assign(new Error(payload.message || payload.error || `Request failed (${res.status})`), {
        status: res.status,
        payload,
      });
    }

    let streamingIndex = -1;
    let donePayload: CollectResponse | null = null;
    let savedId: string | null = null;
    console.info("[Message] Stream opened", { conversation_id: body.conversation_id });
    for await (const { event, data } of parseSSE(res.body)) {
      if (event === "meta") {
        if (data.reply_mode === "stream") {
          setMessages((prev) => {
            const next = [...prev, { role: "assistant" as const, kind: "text" as const, text: "" }];
            streamingIndex = next.length - 1;
            return next;
          });
          console.info("[Frontend] Assistant stream bubble created");
        }
      } else if (event === "chunk") {
        const idx = streamingIndex;
        if (idx < 0) continue;
        setMessages((prev) =>
          prev.map((m, i) =>
            i === idx && m.role === "assistant" && m.kind === "text"
              ? { ...m, text: m.text + (data.text || "") }
              : m,
          ),
        );
      } else if (event === "done") {
        // Keep reading through `saved` so we know DB write finished before
        // applying the result. hasBubble vs persisted stay independent:
        // structured replies may be persisted with no stream bubble.
        donePayload = data as CollectResponse;
        console.info("[Assistant] Response received (done)", {
          reply: donePayload.reply,
          hasMessage: !!donePayload.message,
          matched: donePayload.matched,
        });
      } else if (event === "saved") {
        savedId = data.assistant_message_id || null;
        console.info("[Database] Assistant message saved", { id: savedId });
        console.info("[Notification] Frontend notified (saved)");
      } else if (event === "error") {
        throw Object.assign(new Error(data.message || "Something went wrong generating a reply."), {
          status: 500,
          payload: data,
        });
      }
    }
    if (donePayload) {
      console.info("[Frontend] Conversation refreshed from stream done", {
        hasBubble: streamingIndex >= 0,
        persisted: !!body.conversation_id || !!savedId,
      });
      return {
        data: donePayload,
        hasBubble: streamingIndex >= 0,
        persisted: !!body.conversation_id || !!savedId,
      };
    }
    throw Object.assign(new Error("The connection ended unexpectedly."), { status: 0, payload: {} });
  }

  // Mutate the one "progress" bubble for this run in place — same replace-by-id
  // idiom as commitResult, but keyed by runId since several runs could exist
  // across a long conversation.
  function updateRunBubble(run: OrchRun) {
    setMessages((prev) => prev.map((m) => (m.role === "assistant" && m.kind === "progress" && m.runId === run.run_id ? { ...m, run } : m)));
    syncAwaitingInput(run);
  }

  // Keep the "answer the paused task" target in sync with the run: point at the
  // first task waiting on a missing detail, or clear it once the run moves on.
  function syncAwaitingInput(run: OrchRun) {
    if (run.status === "awaiting_input") {
      const t = run.tasks.find((t) => t.status === "awaiting_input");
      setAwaitingInput(t ? { runId: run.run_id, taskId: t.id } : null);
    } else {
      setAwaitingInput((cur) => (cur && cur.runId === run.run_id ? null : cur));
    }
  }

  // Fill a paused task's missing detail from the user's reply and resume the run.
  async function provideOrchInput(runId: string, taskId: string, answer: string) {
    const next = await api.post<OrchRun>(`/api/automation/orchestrate/${runId}/provide`, { task_id: taskId, answer });
    updateRunBubble(next);
    if (next.status !== "done" && next.status !== "awaiting_confirmation" && next.status !== "awaiting_input") {
      await pollOrchestration(next);
    }
  }

  // Advance a run by repeatedly polling /continue — no long-lived streamed
  // connection (the backend runs a couple of sync workers; a single multi-step
  // run tying one up for its whole duration would risk starving the app), just
  // fast, cheap re-requests until the run settles or pauses for confirmation.
  async function pollOrchestration(run: OrchRun) {
    let current = run;
    while (current.status !== "done" && current.status !== "awaiting_confirmation" && current.status !== "awaiting_input") {
      await new Promise((r) => setTimeout(r, 500));
      try {
        current = await api.post<OrchRun>(`/api/automation/orchestrate/${current.run_id}/continue`, {});
      } catch {
        break; // best-effort: whatever completed stays visible, we just stop polling
      }
      updateRunBubble(current);
    }
  }

  // Approve/decline one sensitive (delete/cancel/etc.) task that's paused a run.
  async function confirmOrchTask(runId: string, taskId: string, approve: boolean) {
    setBusy(true);
    try {
      const next = await api.post<OrchRun>(`/api/automation/orchestrate/${runId}/confirm`, { task_id: taskId, approve });
      updateRunBubble(next);
      if (next.status !== "done") {
        await pollOrchestration(next);
      }
    } catch (err: any) {
      push({
        role: "assistant", kind: "text", tone: "err",
        text: err?.payload?.message || "Couldn't update that task.",
      });
    } finally {
      setBusy(false);
    }
  }

  // Render one /collect response into the transcript. Shared by send() and
  // pickEvent() so a typed turn and a tapped selection-card resume are handled
  // identically: smalltalk/offtopic → plain bubble; still collecting (including
  // an event_selection to disambiguate) → collecting card; complete → run it.
  async function applyCollectResult(
    data: CollectResponse,
    cid: string | null,
    prevFlow: CollectResponse | null,
    opts: { hasBubble?: boolean; persisted?: boolean } = {},
  ) {
    // Two independent questions (previously conflated into one
    // `alreadyPersisted` flag — see streamCollect's `done` handler):
    // - `persisted`: the backend already saved this turn server-side (true
    //   whenever this came from the streaming endpoint with a conversation_id
    //   — see streamCollect), so the client must not call persistMessage again.
    // - `hasBubble`: a "chunk" event actually grew a placeholder bubble for
    //   this turn already, so a structured result should patch it in place
    //   rather than push a new one. A structured, non-prose reply (collecting,
    //   clarify_provider, a live tool-routed read/"both_providers_result",
    //   connect-needed) never streams chunks, so this is false even when
    //   `persisted` is true — the bubble still needs to be pushed here.
    const hasBubble = !!opts.hasBubble;
    const persisted = !!opts.persisted;

    if (!data.matched && (
      data.reply === "clarify_provider"
      || data.reply === "place_confirm"
      || data.reply === "place_selection"
      || data.reply === "event_location_confirm"
      || (data.reply === "event_selection" && !!data.state)
    )) {
      // A pending confirm/disambiguation question — carries its own `state`
      // that must round-trip on the next turn. Rendered like collecting.
      setFlow(data);
      push({ role: "assistant", kind: "collecting", flow: data });
      if (cid && !persisted) {
        persistMessage(cid, "assistant", { kind: "collecting", text: data.message, result: data });
      }
      return;
    }

    if (!data.matched && data.reply === "travel_plan") {
      setFlow(data.state ? data : null);
      activeResultRef.current = null;
      const travelText = data.message || "Here's your trip.";
      push({
        role: "assistant", kind: "result", text: travelText, result: data.result,
        suggestions: data.suggestions?.length ? data.suggestions : undefined,
      });
      if (cid && !persisted) {
        persistMessage(cid, "assistant", {
          kind: "result", text: travelText, result: data.result,
        });
      }
      return;
    }

    if (!data.matched) {
      // Not an automation: the backend classifies it as small talk (greeting,
      // thanks, "what can you do") or an off-topic ask, and always returns a
      // friendly reply — so render it as a normal bubble, not a warning.
      // BUT a matched:false reply can still carry pending state that must
      // round-trip (attendee_confirm / schedule_conflict / delete_scope, like
      // clarify_provider above) — keep it so the next "yes" resolves instead of
      // dead-ending. Replies with no state (greetings/offtopic) still reset.
      setFlow((data as CollectResponse).state ? data : null);
      activeResultRef.current = null;
      // A streamed prose reply already grew a placeholder bubble (see
      // streamCollect). Always sync the FINAL text from `done` onto that
      // bubble — chunks alone are not enough: a StrictMode remount / stale
      // message restore can wipe the placeholder, and contact replies also
      // need the structured card. Returning without applying data.message
      // left the live UI empty while Mongo already had the assistant row.
      if (hasBubble) {
        const contactResult = isContactList((data as CollectResponse).result)
          ? (data as CollectResponse).result
          : undefined;
        const finalText =
          data.message
          || (contactResult ? contactsHeadlineFrom(contactResult) : "")
          || "";
        console.info("[Frontend] Syncing streamed assistant bubble from done", {
          hasMessage: !!finalText,
          contactList: !!contactResult,
          suggestions: data.suggestions?.length || 0,
        });
        setMessages((prev) => {
          const lastIdx = prev.length - 1;
          const last = prev[lastIdx];
          if (last && last.role === "assistant" && (last.kind === "text" || last.kind === "result")) {
            const priorText = last.text || "";
            const priorSuggestions = last.suggestions;
            const priorContext = last.kind === "text" ? last.retrievedContext : undefined;
            return prev.map((m, i) => {
              if (i !== lastIdx) return m;
              if (contactResult) {
                return {
                  role: "assistant" as const,
                  kind: "result" as const,
                  text: finalText || priorText,
                  result: contactResult,
                  suggestions: data.suggestions?.length ? data.suggestions : priorSuggestions,
                };
              }
              return {
                role: "assistant" as const,
                kind: "text" as const,
                // Prefer the authoritative done.message when the bubble is
                // empty/short (wiped race) or when done carries the full text.
                text: finalText && (!priorText || finalText.length >= priorText.length)
                  ? finalText
                  : (priorText || finalText),
                retrievedContext: data.retrieved_context?.length
                  ? data.retrieved_context
                  : priorContext,
                suggestions: data.suggestions?.length ? data.suggestions : priorSuggestions,
              };
            });
          }
          // Placeholder missing (stale restore wiped it) — push from done.
          if (finalText || contactResult) {
            console.info("[Frontend] Streamed bubble missing; pushing from done.message");
            return [
              ...prev,
              contactResult
                ? {
                    role: "assistant" as const,
                    kind: "result" as const,
                    text: finalText,
                    result: contactResult,
                    suggestions: data.suggestions?.length ? data.suggestions : undefined,
                  }
                : {
                    role: "assistant" as const,
                    kind: "text" as const,
                    text: finalText,
                    retrievedContext: data.retrieved_context?.length
                      ? data.retrieved_context
                      : undefined,
                    suggestions: data.suggestions?.length ? data.suggestions : undefined,
                  },
            ];
          }
          return prev;
        });
        return;
      }
      // The backend already owns the wording here — including reading an
      // attached file with Gemini vision when the message asks about one
      // (reply: "attachment_answer"/"attachment_unreadable"/"attachment"), so
      // the client just shows whatever message it sent back. If the message
      // pointed at an uploaded file but nothing could act on it, be honest that
      // files are stored but their contents can't be read yet (image/PDF
      // understanding isn't built) — clearer than the generic line.
      // A contacts list/search inline answer carries structured contacts —
      // render them as cards (name / email / phone), with the prose message as
      // the headline, instead of ignoring result.contacts.
      if (isContactList((data as CollectResponse).result)) {
        const cText = data.message || contactsHeadlineFrom((data as CollectResponse).result) || "";
        push({
          role: "assistant", kind: "result", text: cText,
          result: (data as CollectResponse).result,
          suggestions: data.suggestions?.length ? data.suggestions : undefined,
        });
        if (cid && !persisted) {
          persistMessage(cid, "assistant", { kind: "result", text: cText, result: (data as CollectResponse).result });
        }
        return;
      }
      const ref = data.referenced_attachment;
      const text =
        ref && data.reply === "offtopic"
          ? `I've saved your file (${ref.filename || "attachment"}) 📎 — but I can't read a file's contents yet, so I can't answer questions about what's inside it. I can still add calendar events, set up meetings, send emails, check your schedule, and manage tasks and contacts.`
          : data.message || "I couldn't match that to an automation.";
      push({
        role: "assistant", kind: "text", text,
        retrievedContext: data.retrieved_context?.length ? data.retrieved_context : undefined,
        suggestions: data.suggestions?.length ? data.suggestions : undefined,
      });
      if (cid && !persisted) persistMessage(cid, "assistant", { kind: "text", text });
      return;
    }

    if (!data.complete) {
      setFlow(data);
      push({ role: "assistant", kind: "collecting", flow: data });
      if (cid && !persisted) {
        const ask = data.ask || data.message || (data.questions || []).map((q) => q.question).join(" ");
        persistMessage(cid, "assistant", { kind: "collecting", text: ask, result: data });
      }
      return;
    }

    // Complete, but the service this maps to isn't connected yet.
    if (data.connected === false) {
      setFlow(data);
      const service = data.service_label || "account";
      const warnText = `This needs ${service} connected — open the Dashboard to connect it, then try again.`;
      push({ role: "assistant", kind: "text", tone: "warn", text: warnText });
      if (cid && !persisted) persistMessage(cid, "assistant", { kind: "text", text: warnText });
      return;
    }

    // Backend-owned execution: a connected write already ran server-side this
    // turn (see collect_service._execute_write_now) and returned its result — so
    // render it directly and NEVER call /approve again (that would double-run the
    // action). `executed === false` is a handled execute error.
    if (data.executed !== undefined) {
      const refined = !!(prevFlow && prevFlow.matched && prevFlow.complete && data.intent === prevFlow.intent);
      if (data.executed) {
        // Carry forward only the memory/calendar-context the backend returned (so
        // "move it" resolves the just-created event), never the executed request.
        setFlow(data.state ? ({ matched: true, state: data.state } as CollectResponse) : null);
        const text = data.summary || describeAction(data.intent, data.payload);
        commitResult(
          {
            role: "assistant", kind: "result", text,
            suggestions: data.suggestions?.length ? data.suggestions : undefined,
          },
          refined,
        );
        if (cid) persistMessage(cid, "assistant", { kind: "result", text, tool: data.tool, result: data.success });
      } else {
        setFlow(null);
        const text = data.message || "Something went wrong applying that. Please try again.";
        push({ role: "assistant", kind: "text", tone: "warn", text });
        if (cid) persistMessage(cid, "assistant", { kind: "text", text });
      }
      return;
    }

    // Auto-run immediately: read via /execute, write via /approve.
    // Replace the previous result in place only when this turn refines the SAME
    // request; a new/different intent gets its own result bubble.
    const refining = !!(
      prevFlow && prevFlow.matched && prevFlow.complete && data.intent === prevFlow.intent
    );
    const isWrite = data.mode === "write";
    const path = isWrite ? "/api/automation/approve" : "/api/automation/execute";
    const outcome = await api.post<{ result?: unknown; summary?: string; chat_state?: unknown }>(path, {
      tool: data.tool,
      // Several intents share one tool (a reminder is a calendar event), so the
      // backend needs the intent to describe what it did.
      intent: data.intent,
      params: data.payload,
      state: data.state,
      // So the backend can stash a mail search's result set against this
      // conversation for follow-ups ("open the first one", "summarise it").
      conversation_id: cid,
    });
    // The action just genuinely ran — its pending intent is done. Carry
    // forward only whatever memory/calendar-context `chat_state` the backend
    // returns for THIS finished action (e.g. "remember the event just
    // created" so "move it to 6" works next), never the original `data`
    // (which still describes the now-executed request). Without this, an
    // unrelated later message that happens to re-match the same tool name
    // would silently reuse this finished action's fields and re-run it.
    setFlow(outcome.chat_state !== undefined ? ({ matched: true, state: outcome.chat_state } as CollectResponse) : null);
    // For reads, compose one plain sentence — a list-shaped result (events/
    // mail/places) first, then a backend-provided summary (e.g. weather), then
    // a maps headline — so the user never sees a raw JSON dump. For writes,
    // prefer the backend's own summary (shared with every other client, e.g.
    // the MCP server) and fall back to the local wording only if it's absent.
    const readText =
      sentenceFromResult(outcome.result) || summaryFrom(outcome.result) || mapsHeadlineFrom(outcome.result)
      || contactsHeadlineFrom(outcome.result)
      || "Here's what I found.";
    const resultText = isWrite ? outcome.summary || describeAction(data.intent, data.payload) : readText;
    // Writes show only the plain-language line; reads show their data.
    const resultData = isWrite ? undefined : outcome.result;
    commitResult(
      {
        role: "assistant", kind: "result", text: resultText, result: resultData,
        suggestions: data.suggestions?.length ? data.suggestions : undefined,
      },
      refining,
    );
    if (cid) persistMessage(cid, "assistant", { kind: "result", text: resultText, tool: data.tool, result: resultData });
  }

  // The user tapped one of the event_selection cards. Resume the paused
  // cancel/update by re-calling /collect with the chosen event_id injected into
  // the carried state — the backend's resolution engine short-circuits straight
  // to that exact event (no re-search, no re-asking which one).
  async function pickEvent(option: EventCard) {
    if (busy) return;
    const prevFlow = flow;
    // Carry state whenever present — destination-aware travel uses
    // matched:false event_selection with pending_destination in state.
    const carryState = (prevFlow?.state || null) as
      | { collected?: Record<string, unknown> }
      | null;
    const nextState = {
      ...(carryState || {}),
      collected: { ...(carryState?.collected || {}), event_id: option.event_id },
    };

    const label = option.title + (option.time ? ` (${option.time})` : "");
    push({ role: "user", kind: "text", text: `Selected: ${label}` });
    setBusy(true);

    let cid: string | null = null;
    try {
      cid = await ensureConversation();
      persistMessage(cid, "user", { kind: "text", text: `Selected: ${label}` });
    } catch {
      /* best-effort: chat still works without persistence */
    }

    try {
      // A non-empty message is required by /collect; the title is a natural,
      // safe selection utterance (event_id in the state decides the target).
      const data = await api.post<CollectResponse>("/api/automation/collect", {
        message: option.title,
        state: nextState,
        conversation_id: cid ?? conversationId ?? undefined,
        timezone: browserTimeZone(),
      });
      await applyCollectResult(data, cid, prevFlow);
    } catch (e: any) {
      push({
        role: "assistant",
        kind: "text",
        tone: "err",
        text: e?.payload?.message || e?.message || "Something went wrong.",
      });
    } finally {
      setBusy(false);
      setSidebarRefreshKey((k) => k + 1);
    }
  }

  // Send one user message. It continues/refines the current request when a flow is
  // active (the backend merges it into the same collected state), otherwise starts
  // fresh. Once the request is complete it runs immediately — no approval step.
  async function send(textArg?: string) {
    const text = (textArg ?? input).trim();
    if (!text || busy) return;

    const prevFlow = flow;
    // Carry the prior turn's state whenever it has one — a matched slot-filling
    // flow, OR any matched:false reply that still holds pending state (a
    // "Google or Microsoft?" clarify, an attendee confirm, a scheduling-conflict
    // or delete-scope prompt). Without this the backend loses the question it
    // just asked and a "yes"/"go ahead" dead-ends. (The backend also stashes the
    // confirmation server-side as a fallback — see _remember_pending_confirm.)
    const carryState =
      prevFlow && (prevFlow.matched || prevFlow.state) ? prevFlow.state : null;
    const sentAttachments = attachments;
    push({ role: "user", kind: "text", text, attachments: sentAttachments.length ? sentAttachments : undefined });
    setInput("");
    setAttachments([]); // clear the composer row now that it's part of the sent bubble
    setBusy(true);
    console.info("[Message] User message received", { text: text.slice(0, 80) });

    const attachmentIds = sentAttachments.map((a) => a.attachment_id);

    // Every turn — even text-only — gets a backing conversation, so it shows up
    // in the sidebar and later turns get real cross-turn context. The user's
    // message is persisted here, once, regardless of which path below ends up
    // handling it (the orchestrator or the streaming chat endpoint) — the
    // streaming endpoint persists only the assistant's reply itself, precisely
    // so this one call is never duplicated.
    let cid: string | null = null;
    try {
      cid = await ensureConversation();
      persistMessage(cid, "user", { kind: "text", text, attachment_ids: attachmentIds.length ? attachmentIds : undefined });
      console.info("[Database] User message saved", { conversation_id: cid });
    } catch {
      /* best-effort: chat still works without persistence */
    }

    // If a run is paused waiting for a missing detail (e.g. a Meet's invitee),
    // this message answers THAT task — fill the gap and resume, never start a
    // fresh request that would re-ask for what was already given.
    if (awaitingInput) {
      try {
        await provideOrchInput(awaitingInput.runId, awaitingInput.taskId, text);
      } catch (err: any) {
        push({
          role: "assistant", kind: "text", tone: "err",
          text: err?.payload?.message || "Couldn't apply that answer.",
        });
      } finally {
        setBusy(false);
        setSidebarRefreshKey((k) => k + 1);
      }
      return;
    }

    // A message may name several distinct actions ("schedule a meeting, create
    // a Teams link, and email the agenda"). Ask the orchestrator first; a
    // single-task message gets {single_task: true} back and falls straight
    // through to the existing collect() flow below, unchanged.
    try {
      const orch = await api.post<{ single_task?: boolean } & Partial<OrchRun>>(
        "/api/automation/orchestrate",
        { message: text, conversation_id: cid ?? conversationId ?? undefined },
      );
      if (!orch.single_task && orch.run_id) {
        const run = orch as OrchRun;
        push({ role: "assistant", kind: "progress", runId: run.run_id, run });
        syncAwaitingInput(run);  // may already be paused on a missing detail after the first advance
        if (run.status !== "done") {
          await pollOrchestration(run);
        }
        setBusy(false);
        setSidebarRefreshKey((k) => k + 1);
        return;
      }
    } catch {
      /* best-effort: fall through to the single-task flow below */
    }

    const runCollect = (loc: UserLocation | null) =>
      streamCollect({
        message: text,
        state: carryState,
        conversation_id: cid ?? conversationId ?? undefined,
        attachment_ids: attachmentIds.length ? attachmentIds : undefined,
        user_location: loc ? { lat: loc.lat, lng: loc.lng, accuracy: loc.accuracy } : undefined,
      });

    try {
      // Send a recent fix if we already have one; otherwise ask only when the
      // backend says the query actually needs "here" (below).
      let { data, hasBubble, persisted } = await runCollect(cachedLocation());

      // The query referenced the user's location and we have none yet: trigger
      // the browser permission prompt, then retry the same message with coords.
      if (!data.matched && data.reply === "needs_location") {
        try {
          const loc = await requestLocation();
          ({ data, hasBubble, persisted } = await runCollect(loc));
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

      await applyCollectResult(data, cid, prevFlow, { hasBubble, persisted });
    } catch (e: any) {
      push({
        role: "assistant",
        kind: "text",
        tone: "err",
        text: e?.payload?.message || e?.message || "Something went wrong.",
      });
    } finally {
      setBusy(false);
      setSidebarRefreshKey((k) => k + 1);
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
    <div className="chat-layout">
      <ChatSidebar
        activeId={conversationId}
        refreshKey={sidebarRefreshKey}
        open={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
        onSelect={loadConversation}
        onNewChat={newChat}
        onOpenMemory={() => setMemoryPanelOpen(true)}
      />
      <MemoryPanel open={memoryPanelOpen} onClose={() => setMemoryPanelOpen(false)} />
      <div className="chat">
      <div className="chat-topbar">
        <button
          className="icon-btn sidebar-toggle"
          onClick={() => setSidebarOpen((v) => !v)}
          aria-label="Toggle chat history"
          title="Chat history"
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
                    {m.attachments && m.attachments.length > 0 && (
                      <div className="msg-attachments">
                        {m.attachments.map((a) =>
                          (a.content_type || "").startsWith("image/") ? (
                            <img
                              key={a.attachment_id}
                              className="msg-attach-img"
                              src={`/api/chat/attachments/${a.attachment_id}/file`}
                              alt={a.filename || "attached image"}
                              loading="lazy"
                            />
                          ) : (
                            <span key={a.attachment_id} className="msg-attach-file" title={a.filename}>
                              <span aria-hidden>📄</span>
                              <span className="msg-attach-name">{a.filename || "file"}</span>
                            </span>
                          ),
                        )}
                      </div>
                    )}
                    {m.text && <div>{m.text}</div>}
                  </div>
                </div>
              );
            }
            return (
              <div key={i} className="msg assistant">
                <div className="bubble">
                  {m.kind === "text" && (
                    <>
                      <span className={m.tone === "err" ? "tone-err" : m.tone === "warn" ? "tone-warn" : undefined}>
                        {m.text}
                      </span>
                      {m.retrievedContext && m.retrievedContext.length > 0 && (
                        <div className="retrieved-context-row">
                          {m.retrievedContext.map((r) => (
                            <button
                              key={r.conversation_id}
                              type="button"
                              className="chip retrieved-chip"
                              title="Open this past conversation"
                              onClick={() => loadConversation(r.conversation_id)}
                            >
                              🔗 {r.title || "Past conversation"}
                            </button>
                          ))}
                        </div>
                      )}
                      {/* Contextual next-step suggestions, only under the latest
                          reply so older bubbles don't clutter the transcript. */}
                      {isLast && !busy && (
                        <SuggestionChips items={m.suggestions} onPick={send} disabled={busy} />
                      )}
                    </>
                  )}

                  {m.kind === "collecting" && (
                    <CollectingCard flow={m.flow} active={isLast && !busy} onPick={send} onPickEvent={pickEvent} />
                  )}

                  {m.kind === "result" && (
                    <>
                      {isContactList(m.result) ? (
                        <>
                          {m.text && <span>{m.text}</span>}
                          <ContactListView contacts={contactsFrom(m.result) || []} />
                        </>
                      ) : isMailList(m.result) ? (
                        <MailListView messages={messagesFrom(m.result) || []} />
                      ) : (
                        <span>{m.text}</span>
                      )}
                      <DirectionsPreview result={m.result} />
                      {isLast && !busy && (
                        <SuggestionChips items={m.suggestions} onPick={send} disabled={busy} />
                      )}
                    </>
                  )}

                  {m.kind === "progress" && (
                    <StepsCard run={m.run} onConfirm={(taskId, approve) => confirmOrchTask(m.runId, taskId, approve)} />
                  )}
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
        {attachments.length > 0 && (
          <div className="attach-row">
            {attachments.map((a) => (
              <span key={a.attachment_id} className="attach-chip" title={a.filename}>
                {(a.content_type || "").startsWith("image/") ? (
                  // Same-origin request → the session cookie authenticates it, so the
                  // stored image renders inline as a thumbnail.
                  <img
                    className="attach-thumb"
                    src={`/api/chat/attachments/${a.attachment_id}/file`}
                    alt={a.filename || "image"}
                    loading="lazy"
                  />
                ) : (
                  <span className="attach-icon" aria-hidden>📄</span>
                )}
                <span className="attach-name">{a.filename || "file"}</span>
                <button
                  type="button"
                  className="attach-x"
                  aria-label={`Remove ${a.filename || "file"}`}
                  onClick={() => removeAttachment(a.attachment_id)}
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        )}
        <div className="composer-col">
          <input
            ref={fileInputRef}
            type="file"
            accept={ATTACH_ACCEPT}
            multiple
            hidden
            onChange={onPickFiles}
          />
          <button
            type="button"
            className="attach"
            aria-label="Attach a PDF or image"
            title="Attach a PDF or image"
            disabled={busy || uploading}
            onClick={() => fileInputRef.current?.click()}
          >
            {uploading ? (
              <span className="attach-spin" aria-hidden />
            ) : (
              <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden>
                <path
                  fill="currentColor"
                  d="M16.5 6v11.5c0 2.21-1.79 4-4 4s-4-1.79-4-4V5c0-1.38 1.12-2.5 2.5-2.5S13.5 3.62 13.5 5v10.5c0 .55-.45 1-1 1s-1-.45-1-1V6H10v9.5c0 1.38 1.12 2.5 2.5 2.5s2.5-1.12 2.5-2.5V5c0-2.21-1.79-4-4-4S7 2.79 7 5v11.5c0 3.04 2.46 5.5 5.5 5.5s5.5-2.46 5.5-5.5V6h-1.5z"
                />
              </svg>
            )}
          </button>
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
    </div>
  );
}

// Contextual next-step chips shown under the latest assistant reply (prose or a
// completed action). Tapping one sends it as the next message. Renders nothing
// when there's nothing to suggest, so callers can drop it in unconditionally.
function SuggestionChips({
  items,
  onPick,
  disabled,
}: {
  items?: string[];
  onPick: (text: string) => void;
  disabled?: boolean;
}) {
  if (!items || items.length === 0) return null;
  return (
    <div className="chip-row suggestion-row">
      {items.map((s) => (
        <button
          key={s}
          type="button"
          className="chip suggestion-chip"
          disabled={disabled}
          onClick={() => onPick(s)}
        >
          {s}
        </button>
      ))}
    </div>
  );
}

function CollectingCard({
  flow,
  active,
  onPick,
  onPickEvent,
}: {
  flow: CollectResponse;
  active: boolean;
  onPick: (text: string) => void;
  onPickEvent: (option: EventCard) => void;
}) {
  const chips = flow.questions?.[0]?.suggestions ?? flow.suggestions ?? [];
  const events = flow.event_selection?.events ?? [];
  const places = flow.places ?? placesFrom(flow.result) ?? [];
  const ask = flow.ask || flow.message || (flow.questions || []).map((q) => q.question).join(" ");
  const showPlacePicker =
    active && places.length > 0
    && (flow.reply === "place_selection" || flow.reply === "place_confirm");
  return (
    <div className="turn">
      <p className="ask" style={{ whiteSpace: "pre-wrap" }}>{ask}</p>

      {active && events.length > 0 ? (
        <div className="event-picker">
          {events.map((e) => (
            <button
              key={e.event_id}
              type="button"
              className="event-card"
              onClick={() => onPickEvent(e)}
            >
              <span className="event-card-title">{e.title || "(untitled)"}</span>
              {[e.date, e.time].filter(Boolean).length > 0 && (
                <span className="event-card-when">{[e.date, e.time].filter(Boolean).join(" · ")}</span>
              )}
              {(e.location || (e.attendees && e.attendees.length > 0)) && (
                <span className="event-card-meta">
                  {[e.location, e.attendees && e.attendees.length ? e.attendees.join(", ") : ""]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              )}
            </button>
          ))}
        </div>
      ) : null}

      {showPlacePicker ? (
        <ul className="place-list place-picker">
          {places.map((p, i) => (
            <li key={p.place_id || i}>
              <button
                type="button"
                className="place-row place-pick"
                onClick={() => onPick(p.name || String(i + 1))}
              >
                <span className="place-name">{i + 1}. {p.name || "Unnamed place"}</span>
                {p.address && <span className="place-address">{p.address}</span>}
              </button>
            </li>
          ))}
        </ul>
      ) : null}

      {active && events.length === 0 && !showPlacePicker && chips.length > 0 && (
        <div className="chip-row">
          {chips.map((c) => (
            <button key={c} type="button" className="chip" onClick={() => onPick(c)}>
              {c}
            </button>
          ))}
        </div>
      )}

      {active && showPlacePicker && (flow.suggestions?.length ?? 0) > 0 && (
        <div className="chip-row" style={{ marginTop: 8 }}>
          {(flow.suggestions || []).map((c) => (
            <button key={c} type="button" className="chip" onClick={() => onPick(c)}>
              {c}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

const STEP_ICON: Record<OrchTask["status"], string> = {
  pending: "•",
  running: "⏳",
  done: "✓",
  failed: "✗",
  skipped: "⊘",
  awaiting_confirmation: "⚠",
  awaiting_input: "❓",
};

// The clean {from, subject}-only list for a broad "what are my mails" turn —
// every message shown in full, no snippet/date/truncation (unlike the normal
// prose sentence path, which caps at 5 + "and N more").
function ContactListView({ contacts }: { contacts: Contact[] }) {
  if (contacts.length === 0) return <p className="muted small">No contacts found.</p>;
  return (
    <ul className="contact-list">
      {contacts.map((c, i) => (
        <li key={c.email || i} className="contact-row">
          <div className="contact-name">{c.name || c.email}</div>
          {c.email && <div className="contact-email">Email: {c.email}</div>}
          <div className="contact-phone">Mobile: {c.phone ? c.phone : "Not available"}</div>
        </li>
      ))}
    </ul>
  );
}

function MailListView({ messages }: { messages: MailMessage[] }) {
  if (messages.length === 0) return <p className="muted small">No emails matched.</p>;
  return (
    <ul className="email-list">
      {messages.map((mail, i) => (
        <li key={mail.id || i} className="email-row">
          <div className="email-line">
            <span className="email-from">{fromName(mail.from)}</span>
          </div>
          <div className="email-subject">{mail.subject || "(no subject)"}</div>
        </li>
      ))}
    </ul>
  );
}

// Renders a completed orchestrator task's actual result (the events, emails,
// places, ...) — not just the struck-through step line. Reuses the same result
// parsers as ResultCard so a multi-task run shows real content per step.
function StepResult({ result }: { result?: unknown }) {
  const events = eventsFrom(result);
  const messages = messagesFrom(result);
  const places = placesFrom(result);
  const summary = summaryFrom(result);
  if (events) {
    return events.length === 0 ? (
      <p className="muted small">No events.</p>
    ) : (
      <ul className="event-list">
        {events.map((e, i) => (
          <li key={e.id || i} className="event-row">
            <span className="event-when">{formatEventWhen(e)}</span>
            <span className="event-title">{e.summary || "(no title)"}</span>
            {e.location && <span className="event-loc">{e.location}</span>}
            {e.hangout_link && (
              <a className="event-link" href={e.hangout_link} target="_blank" rel="noreferrer">Join</a>
            )}
          </li>
        ))}
      </ul>
    );
  }
  if (messages) {
    return messages.length === 0 ? (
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
    );
  }
  if (places) {
    return places.length === 0 ? (
      <p className="muted small">No places found.</p>
    ) : (
      <ul className="place-list">
        {places.map((p, i) => (
          <li key={p.place_id || i} className="place-row">
            <span className="place-name">{p.name || "Unnamed place"}</span>
            {p.address && <span className="place-address">{p.address}</span>}
          </li>
        ))}
      </ul>
    );
  }
  if (summary) return <p className="result-text small">{summary}</p>;
  return null;
}

function StepsCard({
  run,
  onConfirm,
}: {
  run: OrchRun;
  onConfirm: (taskId: string, approve: boolean) => void;
}) {
  return (
    <div className="turn steps">
      {run.tasks.map((t) => (
        <div key={t.id} className={`step step-${t.status}`}>
          <span className="step-icon" aria-hidden>{STEP_ICON[t.status] || "•"}</span>
          <span className="step-summary">{t.summary}</span>
          {t.status === "awaiting_confirmation" && (
            <span className="step-confirm">
              <button type="button" className="btn" onClick={() => onConfirm(t.id, true)}>Approve</button>
              <button type="button" className="btn" onClick={() => onConfirm(t.id, false)}>Decline</button>
            </span>
          )}
          {t.status === "awaiting_input" && t.ask && (
            <span className="step-ask">{t.ask} — just type your answer below.</span>
          )}
          {(t.status === "failed" || t.status === "skipped") && t.error && (
            <span className="step-error">{t.error}</span>
          )}
          {t.status === "done" && (
            <div className="step-result">
              <StepResult result={t.result} />
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

// Directions still gets its map image alongside the plain-text sentence —
// that's a genuinely useful visual, not the bordered "card" look this replaced.
function DirectionsPreview({ result }: { result?: unknown }) {
  const directions = directionsFrom(result);
  if (!directions?.static_map_path) return null;
  return (
    <img
      className="static-map"
      src={directions.static_map_path}
      alt="Route map"
      loading="lazy"
      onError={(e) => {
        (e.currentTarget as HTMLImageElement).style.display = "none";
      }}
    />
  );
}
