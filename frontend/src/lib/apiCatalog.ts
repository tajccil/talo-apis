// A data-driven inventory of EVERY backend endpoint, grouped by area.
//
// This is the source of truth for the API Explorer page (a reference/dev
// console). It intentionally lists all routes so you can see and exercise the
// full backend surface from one screen. Keep it in sync with backend/app/api/*
// and backend/app/auth/routes.py.

export type HttpMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

export interface QueryParam {
  name: string;
  placeholder?: string;
  note?: string;
}

export interface Endpoint {
  method: HttpMethod;
  // Path template. Path params are written as :name and rendered as inputs.
  path: string;
  summary: string;
  // Named path params (derived from :name segments, but listed for labels/notes).
  pathParams?: QueryParam[];
  query?: QueryParam[];
  // Prefilled JSON body example. Presence => a JSON body editor is shown.
  bodyExample?: string;
  // File upload endpoint (multipart/form-data).
  multipart?: { fileField: string; extraFields?: QueryParam[] };
  // Extra guidance shown under the endpoint.
  note?: string;
  // Response is a binary/image (render inline instead of parsing JSON).
  binary?: boolean;
  // Streaming (SSE) response — the invoker reads it as text.
  stream?: boolean;
  // Requires an authenticated session.
  auth?: boolean;
}

export interface EndpointGroup {
  name: string;
  blurb: string;
  endpoints: Endpoint[];
}

export const API_CATALOG: EndpointGroup[] = [
  {
    name: "System",
    blurb: "Health and configuration status.",
    endpoints: [
      {
        method: "GET",
        path: "/api/health",
        summary: "Health check — app status, feature flags and missing config.",
      },
    ],
  },
  {
    name: "Auth",
    blurb: "Sign-in, registration and provider OAuth start URLs.",
    endpoints: [
      {
        method: "POST",
        path: "/api/auth/register",
        summary: "Create an email/password account and start a session.",
        bodyExample: JSON.stringify(
          { email: "you@example.com", password: "change-me-please-12+", display_name: "You" },
          null,
          2,
        ),
      },
      {
        method: "POST",
        path: "/api/auth/login",
        summary: "Verify email/password and start a session.",
        bodyExample: JSON.stringify({ email: "you@example.com", password: "change-me-please-12+" }, null, 2),
      },
      {
        method: "POST",
        path: "/api/auth/forgot-password",
        summary: "Trigger a password reset email (never reveals if the email exists).",
        bodyExample: JSON.stringify({ email: "you@example.com" }, null, 2),
      },
      {
        method: "POST",
        path: "/api/auth/reset-password",
        summary: "Consume a single-use reset token and set a new password.",
        bodyExample: JSON.stringify({ token: "reset-token-here", new_password: "change-me-please-12+" }, null, 2),
      },
      {
        method: "GET",
        path: "/api/auth/login/google",
        summary: "Start 'Continue with Google' — returns a consent URL.",
        query: [{ name: "return_to", placeholder: "/dashboard" }],
      },
      {
        method: "GET",
        path: "/api/auth/signin/microsoft",
        summary: "Start 'Continue with Microsoft' sign-in — returns a consent URL.",
        query: [{ name: "return_to", placeholder: "/dashboard" }],
      },
      {
        method: "GET",
        path: "/api/auth/login/microsoft",
        summary: "Connect the signed-in user's Outlook calendar — returns a consent URL.",
        query: [{ name: "return_to", placeholder: "/dashboard" }],
        auth: true,
      },
      {
        method: "POST",
        path: "/api/auth/google/mobile",
        summary: "Exchange a native Google id_token for an app session.",
        bodyExample: JSON.stringify({ id_token: "google-id-token" }, null, 2),
      },
      // Apple Sign-In (POST /api/auth/apple/mobile) is hidden here until real
      // Apple Developer credentials (APPLE_CLIENT_ID) are configured -- the
      // backend route exists and is fully implemented/tested, but always
      // returns 503 apple_not_configured without them, so listing it here
      // would just be a dead entry. Restore this block once APPLE_CLIENT_ID
      // is set in backend/.env:
      //   {
      //     method: "POST",
      //     path: "/api/auth/apple/mobile",
      //     summary: "Exchange a native Apple identity token for an app session.",
      //     bodyExample: JSON.stringify({ identity_token: "apple-identity-token" }, null, 2),
      //   },
      {
        method: "GET",
        path: "/api/auth/me",
        summary: "The current signed-in user.",
        auth: true,
      },
      {
        method: "POST",
        path: "/api/auth/logout",
        summary: "Clear the session cookie.",
        auth: true,
      },
    ],
  },
  {
    name: "Connections",
    blurb: "Connect/disconnect each service and inspect its capabilities.",
    endpoints: [
      {
        method: "GET",
        path: "/api/connections",
        summary: "Status for every connectable-service dashboard card.",
        auth: true,
      },
      {
        method: "GET",
        path: "/api/connections/:service/capabilities",
        summary: "List a connector's capabilities.",
        pathParams: [{ name: "service", placeholder: "gmail", note: "gmail | calendar | contacts | tasks | meet | maps …" }],
        auth: true,
      },
      {
        method: "POST",
        path: "/api/connections/:service/connect",
        summary: "Begin incremental OAuth consent for a service.",
        pathParams: [{ name: "service", placeholder: "gmail" }],
        bodyExample: JSON.stringify({ return_to: "/dashboard" }, null, 2),
        auth: true,
      },
      {
        method: "POST",
        path: "/api/connections/:service/disconnect",
        summary: "Disconnect a single service.",
        pathParams: [{ name: "service", placeholder: "gmail" }],
        auth: true,
      },
      {
        method: "POST",
        path: "/api/connections/account/revoke",
        summary: "Full disconnect: revoke all provider grants and delete tokens.",
        auth: true,
      },
    ],
  },
  {
    name: "Location",
    blurb: "Live device-location tracking — the latest fix per user, powering travel planning.",
    endpoints: [
      {
        method: "POST",
        path: "/api/location/ping",
        summary: "Store the user's latest device location (called periodically by the client).",
        bodyExample: JSON.stringify(
          { lat: 51.5074, lng: -0.1278, accuracy: 8, timezone: "Europe/London" },
          null,
          2,
        ),
        auth: true,
      },
      {
        method: "GET",
        path: "/api/location",
        summary: "The live user context: coordinates, cached address, city/country, timezone, freshness.",
        auth: true,
      },
      {
        method: "DELETE",
        path: "/api/location",
        summary: "Forget the stored location (tracking off / privacy).",
        auth: true,
      },
    ],
  },
  {
    name: "Calendar",
    blurb: "Unified events across Google, Outlook and iOS.",
    endpoints: [
      {
        method: "GET",
        path: "/api/calendar/events",
        summary: "Merged/deduped/sorted events across providers.",
        query: [
          { name: "start", placeholder: "2026-07-15T00:00:00Z", note: "ISO 8601; default = now" },
          { name: "end", placeholder: "2026-07-22T00:00:00Z", note: "ISO 8601; default = +7 days" },
        ],
        auth: true,
      },
      {
        method: "POST",
        path: "/api/calendar/ios-sync",
        summary: "Full-replace the user's iOS EventKit synced events.",
        bodyExample: JSON.stringify(
          {
            events: [
              {
                title: "Standup",
                start_time: "2026-07-16T09:00:00Z",
                end_time: "2026-07-16T09:15:00Z",
                location: "Zoom",
              },
            ],
          },
          null,
          2,
        ),
        auth: true,
      },
    ],
  },
  {
    name: "Brief",
    blurb: "The Daily Brief.",
    endpoints: [
      {
        method: "GET",
        path: "/api/brief/daily",
        summary: "Today's Daily Brief (events-only MVP).",
        query: [{ name: "date", placeholder: "2026-07-15", note: "YYYY-MM-DD; default = today" }],
        auth: true,
      },
    ],
  },
  {
    name: "Audit",
    blurb: "Security/activity audit log.",
    endpoints: [
      {
        method: "GET",
        path: "/api/audit/logs",
        summary: "Most recent audit entries, newest first.",
        query: [{ name: "limit", placeholder: "50", note: "1–200" }],
        auth: true,
      },
    ],
  },
  {
    name: "Chat",
    blurb: "Conversations, messages and attachments.",
    endpoints: [
      {
        method: "GET",
        path: "/api/chat/conversations",
        summary: "List conversations, newest-updated first.",
        query: [
          { name: "limit", placeholder: "50", note: "1–100" },
          { name: "offset", placeholder: "0" },
        ],
        auth: true,
      },
      {
        method: "POST",
        path: "/api/chat/conversations",
        summary: "Start a new conversation.",
        bodyExample: JSON.stringify({ title: "My conversation" }, null, 2),
        auth: true,
      },
      {
        method: "GET",
        path: "/api/chat/conversations/:conversation_id",
        summary: "Full conversation: messages in order, attachments nested.",
        pathParams: [{ name: "conversation_id" }],
        auth: true,
      },
      {
        method: "DELETE",
        path: "/api/chat/conversations/:conversation_id",
        summary: "Delete a conversation, its messages and attachment files.",
        pathParams: [{ name: "conversation_id" }],
        auth: true,
      },
      {
        method: "GET",
        path: "/api/chat/conversations/:conversation_id/messages",
        summary: "Messages oldest-first, paginated.",
        pathParams: [{ name: "conversation_id" }],
        query: [
          { name: "limit", placeholder: "200", note: "1–500" },
          { name: "offset", placeholder: "0" },
        ],
        auth: true,
      },
      {
        method: "POST",
        path: "/api/chat/conversations/:conversation_id/messages",
        summary: "Append a message and link uploaded attachments.",
        pathParams: [{ name: "conversation_id" }],
        bodyExample: JSON.stringify(
          { role: "user", text: "Hello", attachment_ids: [] },
          null,
          2,
        ),
        auth: true,
      },
      {
        method: "GET",
        path: "/api/chat/conversations/:conversation_id/attachments",
        summary: "A conversation's attachments (including unlinked), newest first.",
        pathParams: [{ name: "conversation_id" }],
        auth: true,
      },
      {
        method: "GET",
        path: "/api/chat/conversations/:conversation_id/summary",
        summary: "The rolling conversation summary.",
        pathParams: [{ name: "conversation_id" }],
        auth: true,
      },
      {
        method: "GET",
        path: "/api/chat/conversations/:conversation_id/retrieval-debug",
        summary: "Which past conversations/memories fed the last reply.",
        pathParams: [{ name: "conversation_id" }],
        auth: true,
      },
      {
        method: "POST",
        path: "/api/chat/attachments",
        summary: "Upload a PDF/JPEG/PNG and queue it for extraction.",
        multipart: {
          fileField: "file",
          extraFields: [{ name: "conversation_id", placeholder: "(optional) link to a conversation" }],
        },
        auth: true,
      },
      {
        method: "GET",
        path: "/api/chat/attachments/:attachment_id",
        summary: "One attachment's metadata (owner only).",
        pathParams: [{ name: "attachment_id" }],
        auth: true,
      },
      {
        method: "GET",
        path: "/api/chat/attachments/:attachment_id/file",
        summary: "Stream the stored file inline (owner only).",
        pathParams: [{ name: "attachment_id" }],
        binary: true,
        auth: true,
      },
      {
        method: "DELETE",
        path: "/api/chat/attachments/:attachment_id",
        summary: "Delete an attachment row and its stored file.",
        pathParams: [{ name: "attachment_id" }],
        auth: true,
      },
    ],
  },
  {
    name: "Memory",
    blurb: "Stable facts the assistant remembers.",
    endpoints: [
      {
        method: "GET",
        path: "/api/chat/memory",
        summary: "List remembered facts.",
        query: [{ name: "category", placeholder: "(optional) filter by category" }],
        auth: true,
      },
      {
        method: "POST",
        path: "/api/chat/memory",
        summary: "Manually create a memory.",
        bodyExample: JSON.stringify({ category: "preference", content: "Prefers window seats." }, null, 2),
        auth: true,
      },
      {
        method: "PATCH",
        path: "/api/chat/memory/:memory_id",
        summary: "Edit a memory's category/content.",
        pathParams: [{ name: "memory_id" }],
        bodyExample: JSON.stringify({ category: "preference", content: "Updated fact." }, null, 2),
        auth: true,
      },
      {
        method: "DELETE",
        path: "/api/chat/memory/:memory_id",
        summary: "Delete a memory.",
        pathParams: [{ name: "memory_id" }],
        auth: true,
      },
    ],
  },
  {
    name: "Maps",
    blurb: "Places, directions and distances (Google Maps proxy).",
    endpoints: [
      {
        method: "POST",
        path: "/api/maps/search",
        summary: "Places search, or fetch one place by place_id.",
        bodyExample: JSON.stringify({ query: "coffee near Times Square", max_results: 5 }, null, 2),
        auth: true,
      },
      {
        method: "POST",
        path: "/api/maps/directions",
        summary: "Directions between two points.",
        bodyExample: JSON.stringify(
          { origin: "Times Square, NYC", destination: "Central Park, NYC", travel_mode: "walking" },
          null,
          2,
        ),
        auth: true,
      },
      {
        method: "POST",
        path: "/api/maps/distance-matrix",
        summary: "Distance/time matrix between origins and destinations.",
        bodyExample: JSON.stringify(
          { origins: ["Times Square, NYC"], destinations: ["Central Park, NYC"], travel_mode: "driving" },
          null,
          2,
        ),
        auth: true,
      },
      {
        method: "GET",
        path: "/api/maps/static-map",
        summary: "Proxy a Google Static Maps image (keeps the API key server-side).",
        query: [
          { name: "center", placeholder: "40.758,-73.985" },
          { name: "zoom", placeholder: "13" },
          { name: "size", placeholder: "600x400" },
          { name: "scale", placeholder: "2" },
          { name: "markers", placeholder: "40.758,-73.985" },
        ],
        binary: true,
        auth: true,
      },
    ],
  },
  {
    name: "Automation",
    blurb: "Tool catalog, natural-language interpret/collect/orchestrate, execute/approve and workflows.",
    endpoints: [
      {
        method: "GET",
        path: "/api/automation/tools",
        summary: "Tool catalog (name, connector, action, mode, schema).",
        auth: true,
      },
      {
        method: "POST",
        path: "/api/automation/interpret",
        summary: "Route an instruction to tool suggestions.",
        bodyExample: JSON.stringify({ instruction: "email John the notes from today" }, null, 2),
        auth: true,
      },
      {
        method: "POST",
        path: "/api/automation/collect",
        summary: "Slot-fill flow for one message; compiles a tool payload when complete.",
        bodyExample: JSON.stringify(
          { message: "schedule a meeting tomorrow at 3pm", state: null, conversation_id: null },
          null,
          2,
        ),
        auth: true,
      },
      {
        method: "POST",
        path: "/api/automation/chat/stream",
        summary: "Streaming (SSE) variant of collect — prose streams; result in a 'done' event.",
        bodyExample: JSON.stringify({ message: "what's on my calendar this week?", state: null }, null, 2),
        stream: true,
        auth: true,
      },
      {
        method: "POST",
        path: "/api/automation/orchestrate",
        summary: "Split a message into ordered tasks and run the first ready batch.",
        bodyExample: JSON.stringify(
          { message: "find a coffee shop nearby and add a 4pm reminder", conversation_id: null },
          null,
          2,
        ),
        auth: true,
      },
      {
        method: "POST",
        path: "/api/automation/orchestrate/:run_id/continue",
        summary: "Advance a run by one ready batch (client polls).",
        pathParams: [{ name: "run_id" }],
        auth: true,
      },
      {
        method: "POST",
        path: "/api/automation/orchestrate/:run_id/confirm",
        summary: "Approve/decline a sensitive paused task.",
        pathParams: [{ name: "run_id" }],
        bodyExample: JSON.stringify({ task_id: "task-id", approve: true }, null, 2),
        auth: true,
      },
      {
        method: "POST",
        path: "/api/automation/orchestrate/:run_id/provide",
        summary: "Supply a missing detail for an awaiting-input task.",
        pathParams: [{ name: "run_id" }],
        bodyExample: JSON.stringify({ task_id: "task-id", answer: "the answer" }, null, 2),
        auth: true,
      },
      {
        method: "POST",
        path: "/api/automation/execute",
        summary: "Read tools run now; write tools return a preview.",
        bodyExample: JSON.stringify({ tool: "calendar.list_events", params: {}, confirmed: false }, null, 2),
        auth: true,
      },
      {
        method: "POST",
        path: "/api/automation/approve",
        summary: "Execute a previously-previewed write after explicit approval.",
        bodyExample: JSON.stringify({ tool: "calendar.create_event", params: {}, state: null }, null, 2),
        auth: true,
      },
      {
        method: "GET",
        path: "/api/automation/workflows",
        summary: "List the user's workflows.",
        auth: true,
      },
      {
        method: "POST",
        path: "/api/automation/workflows",
        summary: "Create a workflow.",
        bodyExample: JSON.stringify(
          {
            name: "Morning brief",
            natural_language_goal: "Send me a daily summary at 8am",
            trigger_type: "schedule",
            enabled: true,
          },
          null,
          2,
        ),
        auth: true,
      },
      {
        method: "GET",
        path: "/api/automation/workflows/:workflow_id",
        summary: "Get one workflow.",
        pathParams: [{ name: "workflow_id" }],
        auth: true,
      },
      {
        method: "PATCH",
        path: "/api/automation/workflows/:workflow_id",
        summary: "Update workflow fields.",
        pathParams: [{ name: "workflow_id" }],
        bodyExample: JSON.stringify({ enabled: false }, null, 2),
        auth: true,
      },
      {
        method: "DELETE",
        path: "/api/automation/workflows/:workflow_id",
        summary: "Delete a workflow.",
        pathParams: [{ name: "workflow_id" }],
        auth: true,
      },
      {
        method: "GET",
        path: "/api/automation/workflows/:workflow_id/runs",
        summary: "List a workflow's runs.",
        pathParams: [{ name: "workflow_id" }],
        auth: true,
      },
      {
        method: "POST",
        path: "/api/automation/workflows/:workflow_id/run",
        summary: "Execute a workflow's action now.",
        pathParams: [{ name: "workflow_id" }],
        auth: true,
      },
    ],
  },
];

// Extract :param names from a path template.
export function pathParamNames(path: string): string[] {
  return (path.match(/:([a-zA-Z_]+)/g) || []).map((s) => s.slice(1));
}
