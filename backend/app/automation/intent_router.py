"""Deterministic, dependency-free intent router.

Maps a natural-language instruction to candidate tools and a best-effort set of
extracted parameters. It is intentionally rule-based so the app works without any
external LLM; the same interface can later be backed by an LLM by replacing
`route()` -- callers only depend on the returned shape.
"""
from __future__ import annotations

import re

from app.automation import gmail_query, location

# (keywords -> tool). First match wins per phrase; multiple suggestions returned.
_RULES = [
    # Count/"how many" questions want a NUMBER, not a list -- checked before
    # every other mail rule (including the bare "unread" listing rule right
    # below) so "how many unread emails"/"count unread emails" is never
    # mis-routed to a listing tool and truncated to that list's max_results.
    (("count", "unread"), "gmail_count_messages"),
    (("count", "email"), "gmail_count_messages"),
    (("count", "mail"), "gmail_count_messages"),
    (("how", "many", "unread"), "gmail_count_messages"),
    (("how", "many", "email"), "gmail_count_messages"),
    (("how", "many", "mail"), "gmail_count_messages"),
    (("number", "of", "unread"), "gmail_count_messages"),
    (("number", "of", "email"), "gmail_count_messages"),
    (("number", "of", "mail"), "gmail_count_messages"),
    (("unread", "count"), "gmail_count_messages"),
    (("total", "unread"), "gmail_count_messages"),
    (("total", "email"), "gmail_count_messages"),
    (("total", "mail"), "gmail_count_messages"),
    (("unread",), "gmail_list_unread"),
    # "draft" now lists the Drafts folder (read-only) -- Gmail has no
    # compose/create-draft capability any more.
    (("draft",), "gmail_list_drafts"),
    # Email send/search must beat the single-word "agenda" calendar-read rule
    # below -- "email the meeting agenda to Bob" is about sending mail, not
    # reading the calendar, even though it contains the word "agenda".
    (("send", "email"), "gmail_send_message"),
    (("send", "mail"), "gmail_send_message"),
    # Reading the calendar ("what do I have today", "my agenda") must be matched
    # BEFORE the create/schedule rules below, so "my schedule today" lists events
    # instead of trying to create one. Kept specific to avoid false positives
    # (e.g. NOT ("what","today"), which would steal "what's the weather today").
    (("agenda",), "calendar_list_events"),
    (("upcoming",), "calendar_list_events"),
    (("my", "schedule"), "calendar_list_events"),
    (("schedule", "today"), "calendar_list_events"),
    # "what do I have today" lists the calendar, but must NOT steal a message
    # that names another domain ("what tasks do I have", "any new email",
    # "what todos …", "on my plate/table").
    (("what", "have"), "calendar_list_events",
     ("task", "tasks", "todo", "todos", "to-do", "to-dos", "to do",
      "email", "mail", "weather", "forecast", "temperature", "note", "notes",
      "contact", "contacts", "plate", "table")),
    (("list", "event"), "calendar_list_events"),
    (("show", "event"), "calendar_list_events"),
    (("on", "my", "calendar"), "calendar_list_events"),
    (("calendar", "today"), "calendar_list_events"),
    # Cancel/delete must beat generic "meeting" / "schedule" create rules.
    (("cancel", "meeting"), "calendar_cancel_event"),
    (("cancel", "event"), "calendar_cancel_event"),
    (("delete", "meeting"), "calendar_cancel_event"),
    (("delete", "event"), "calendar_cancel_event"),
    (("remove", "meeting"), "calendar_cancel_event"),
    (("remove", "event"), "calendar_cancel_event"),
    (("cancel", "appointment"), "calendar_cancel_event"),
    (("reschedule",), "calendar_update_event"),
    (("move", "meeting"), "calendar_update_event"),
    (("move", "event"), "calendar_update_event"),
    (("change", "meeting"), "calendar_update_event"),
    (("update", "event"), "calendar_update_event"),
    (("edit", "event"), "calendar_update_event"),
    (("edit", "meeting"), "calendar_update_event"),
    (("rename", "meeting"), "calendar_update_event"),
    (("am", "free"), "calendar_find_free_time"),
    (("free", "at"), "calendar_find_free_time"),
    (("find", "free"), "calendar_find_free_time"),
    (("which", "calendars"), "calendar_list_calendars"),
    (("list", "calendars"), "calendar_list_calendars"),
    (("view", "today"), "calendar_list_events"),
    (("today", "calendar"), "calendar_list_events"),
    (("view", "calendar"), "calendar_list_events"),
    (("another", "event"), "calendar_create_event"),
    (("schedule", "meeting"), "meet_create_meeting"),
    # "meeting"/"meet" create a meeting — UNLESS the message is about travelling
    # to one ("leave for my meeting", "reach before the meeting", "commute").
    # Those trip cues let it fall through to the travel_plan_trip rules below.
    (("meeting",), "meet_create_meeting",
     ("leave", "commute", "reach", "navigate", "take me", "get there", "how long",
      "invitation", "invite", "invited", "arrived")),
    (("meet",), "meet_create_meeting",
     ("leave", "commute", "reach", "navigate", "take me", "get there", "how long",
      "invitation", "invite", "invited", "arrived")),
    (("create", "event"), "calendar_create_event"),
    (("add", "event"), "calendar_create_event"),
    (("new", "event"), "calendar_create_event"),
    (("calendar", "event"), "calendar_create_event"),
    (("book", "event"), "calendar_create_event"),
    (("set", "event"), "calendar_create_event"),
    (("schedule",), "calendar_create_event"),
    # Bare "email"/"mail" used to fire a Gmail search on ANY message merely
    # containing the word (e.g. "email me the details", "check your mail
    # later") -- require an actual inbox-check verb alongside it, so a tool
    # only fires when the user explicitly wants to search/read email.
    (("check", "email"), "gmail_search_messages"),
    (("check", "mail"), "gmail_search_messages"),
    (("search", "email"), "gmail_search_messages"),
    (("search", "mail"), "gmail_search_messages"),
    (("find", "email"), "gmail_search_messages"),
    (("read", "email"), "gmail_search_messages"),
    (("any", "email"), "gmail_search_messages"),
    (("new", "email"), "gmail_search_messages"),
    # "what emails did I RECEIVE yesterday" — the one natural read verb the rules
    # above don't already cover. Every tuple requires email/mail so it can only
    # match a mail request, never shadow a calendar/task/contact intent; send/
    # draft rules sit above so "send an email" still wins. NB: "got today" / "miss
    # today" / "any email" already route via the today/date/"any" rules, so no
    # get/got/miss tuples are added — those substrings collide with forget/forgot/
    # budget/dismiss and would mis-route "forget the email".
    (("receive", "email"), "gmail_search_messages"),
    (("receive", "mail"), "gmail_search_messages"),
    (("received", "email"), "gmail_search_messages"),
    (("received", "mail"), "gmail_search_messages"),
    (("receiving", "email"), "gmail_search_messages"),
    # Everyday "show/list/see my emails", "latest/recent/today's mail" and
    # "emails from <someone>" -- all read requests. Send stays above so
    # "send an email" still wins over these; the actual query (from:, newer_than:,
    # ...) is built from the full message text in gmail_query.build_gmail_query.
    (("show", "email"), "gmail_search_messages"),
    (("show", "mail"), "gmail_search_messages"),
    (("list", "email"), "gmail_search_messages"),
    (("list", "mail"), "gmail_search_messages"),
    (("see", "email"), "gmail_search_messages"),
    (("see", "mail"), "gmail_search_messages"),
    (("read", "latest"), "gmail_search_messages"),
    (("latest", "email"), "gmail_search_messages"),
    (("latest", "mail"), "gmail_search_messages"),
    (("older", "email"), "gmail_search_messages"),
    (("older", "mail"), "gmail_search_messages"),
    (("show", "older"), "gmail_search_messages"),
    (("recent", "email"), "gmail_search_messages"),
    (("recent", "mail"), "gmail_search_messages"),
    (("today", "email"), "gmail_search_messages"),
    (("today", "mail"), "gmail_search_messages"),
    (("from", "email"), "gmail_search_messages"),
    (("from", "mail"), "gmail_search_messages"),
    (("inbox",), "gmail_search_messages"),
    # Deep-read verbs naming a mail noun ("explain the Gemini email", "summarise
    # my emails", "open the invoice email") — a read that the deep-read path
    # (collect_service) fulfils by searching then synthesising an answer.
    (("explain", "email"), "gmail_search_messages"),
    (("explain", "mail"), "gmail_search_messages"),
    (("summarize", "email"), "gmail_search_messages"),
    (("summarise", "email"), "gmail_search_messages"),
    (("summarize", "mail"), "gmail_search_messages"),
    (("summarise", "mail"), "gmail_search_messages"),
    (("open", "email"), "gmail_search_messages"),
    (("open", "mail"), "gmail_search_messages"),
    # Folder/category awareness -- all route to the same search tool; the
    # actual Gmail query operator (is:starred, in:spam, category:*, ...) is
    # built from the full message text in gmail_query.build_gmail_query.
    (("starred",), "gmail_search_messages"),
    (("important", "email"), "gmail_search_messages"),
    (("important", "mail"), "gmail_search_messages"),
    (("spam",), "gmail_search_messages"),
    (("junk", "mail"), "gmail_search_messages"),
    (("trash", "email"), "gmail_search_messages"),
    (("deleted", "email"), "gmail_search_messages"),
    (("sent", "email"), "gmail_search_messages"),
    (("sent", "mail"), "gmail_search_messages"),
    (("promotions",), "gmail_search_messages"),
    (("social", "emails"), "gmail_search_messages"),
    (("updates", "emails"), "gmail_search_messages"),
    (("forums",), "gmail_search_messages"),
    (("primary", "inbox"), "gmail_search_messages"),
    # Action-based / semantic email categories (still all a search, with the
    # concept term seeded into the Gmail query text).
    (("invoice",), "gmail_search_messages"),
    (("invoices",), "gmail_search_messages"),
    (("approval",), "gmail_search_messages"),
    (("approvals",), "gmail_search_messages"),
    (("meeting", "invitation"), "gmail_search_messages"),
    (("meeting", "invite"), "gmail_search_messages"),
    (("meeting", "invited"), "gmail_search_messages"),
    (("resume",), "gmail_search_messages"),
    (("resumes",), "gmail_search_messages"),
    (("purchase", "order"), "gmail_search_messages"),
    (("contract",), "gmail_search_messages"),
    (("travel", "confirmation"), "gmail_search_messages"),
    (("otp",), "gmail_search_messages"),
    (("receipt",), "gmail_search_messages"),
    (("shipping",), "gmail_search_messages"),
    (("job", "application"), "gmail_search_messages"),
    (("create", "contact"), "contacts_create_contact"),
    # "the contact list", "list/show/all my contacts" -> LIST the whole address
    # book, not a name search. Kept above the bare ("contact",) search rule so a
    # request for the whole list isn't misread as a search needing a name.
    # Explicit search verbs are excluded so "search/find my contacts for X" still
    # routes to the search tool.
    (("contact", "list"), "contacts_list_contacts", ("search", "find", "lookup", "look up")),
    (("contacts", "list"), "contacts_list_contacts", ("search", "find", "lookup", "look up")),
    (("list", "contacts"), "contacts_list_contacts"),
    (("show", "contacts"), "contacts_list_contacts", ("search", "find")),
    (("all", "contacts"), "contacts_list_contacts"),
    (("my", "contacts"), "contacts_list_contacts", ("search", "find", "lookup", "look up")),
    # "what/which contacts do I have", "who are my contacts", "how many contacts"
    # are LIST requests, not a name search — keep them above the bare search rule.
    (("what", "contacts"), "contacts_list_contacts", ("search", "find", "lookup", "look up")),
    (("which", "contacts"), "contacts_list_contacts", ("search", "find", "lookup", "look up")),
    (("who", "contacts"), "contacts_list_contacts"),
    (("how many", "contacts"), "contacts_list_contacts"),
    (("contact",), "contacts_search_contacts"),
    (("free", "slot"), "calendar_find_free_time"),
    (("free", "time"), "calendar_find_free_time"),
    (("availability",), "calendar_find_free_time"),
    (("calendar",), "calendar_list_events"),
    (("create", "task"), "tasks_create_task"),
    # "add a task ..." / "new task ..." / "make a task" are creates, not list.
    (("add", "task"), "tasks_create_task"),
    (("new", "task"), "tasks_create_task"),
    (("make", "task"), "tasks_create_task"),
    (("start", "task"), "tasks_create_task"),
    (("another", "task"), "tasks_create_task"),
    (("pending", "task"), "tasks_list_tasks"),
    (("show", "pending"), "tasks_list_tasks"),
    # Count/"how many tasks" is a LIST (number from the result), never a
    # complete — otherwise "how many tasks … not done" matches done+task.
    (("how", "many", "task"), "tasks_list_tasks"),
    (("how", "many", "todo"), "tasks_list_tasks"),
    (("count", "task"), "tasks_list_tasks"),
    (("count", "todo"), "tasks_list_tasks"),
    # Workload idioms → Tasks (not calendar), even when "today" is present.
    (("on", "my", "table"), "tasks_list_tasks"),
    (("on", "the", "table"), "tasks_list_tasks"),
    (("on", "my", "plate"), "tasks_list_tasks"),
    (("on", "the", "plate"), "tasks_list_tasks"),
    # Bulk complete ("mark everything/all as done", "complete all") before
    # single-title complete, so "everything" is never treated as a task name.
    (("mark", "everything", "done"), "tasks_complete_task"),
    (("mark", "all", "done"), "tasks_complete_task"),
    (("mark", "everything", "complete"), "tasks_complete_task"),
    (("mark", "all", "complete"), "tasks_complete_task"),
    (("complete", "all"), "tasks_complete_task"),
    (("finish", "all"), "tasks_complete_task"),
    (("complete", "everything"), "tasks_complete_task"),
    (("finish", "everything"), "tasks_complete_task"),
    # Task writes must beat the generic ("task",) list rule below.
    (("complete", "task"), "tasks_complete_task"),
    (("mark", "task"), "tasks_complete_task"),
    # "not done" / "aren't done" are LIST filters, not complete verbs.
    (("done", "task"), "tasks_complete_task",
     ("not done", "aren't done", "arent done", "how many")),
    (("finish", "task"), "tasks_complete_task"),
    (("tick", "task"), "tasks_complete_task"),
    # "mark X as done" / "mark X complete" -- the word "task" is often implied.
    (("mark", "done"), "tasks_complete_task"),
    (("mark", "complete"), "tasks_complete_task"),
    (("delete", "task"), "tasks_delete_task"),
    (("remove", "task"), "tasks_delete_task"),
    (("rename", "task"), "tasks_update_task"),
    (("update", "task"), "tasks_update_task"),
    (("edit", "task"), "tasks_update_task"),
    (("change", "task"), "tasks_update_task"),
    (("task",), "tasks_list_tasks"),
    # OneNote (Microsoft-only). "create note"/"onenote" beat the generic reads.
    (("create", "note"), "onenote_create_page"),
    (("add", "note"), "onenote_create_page"),
    (("new", "note"), "onenote_create_page"),
    (("onenote", "page"), "onenote_create_page"),
    (("search", "note"), "onenote_search_pages"),
    (("find", "note"), "onenote_search_pages"),
    (("notebook",), "onenote_list_notebooks"),
    (("my", "notes"), "onenote_list_pages"),
    (("onenote",), "onenote_list_pages"),
    # Teams (Microsoft-only; reads need an org account + admin consent).
    # "chat" cues win over the generic "my teams" so "teams chats" -> chats.
    (("teams", "chat"), "microsoft_teams_list_chats"),
    (("teams", "chats"), "microsoft_teams_list_chats"),
    (("my", "chats"), "microsoft_teams_list_chats"),
    (("my", "teams"), "microsoft_teams_list_teams"),
    (("list", "teams"), "microsoft_teams_list_teams"),
    (("forecast",), "weather_forecast"),
    (("weather",), "weather_current"),
    (("temperature",), "weather_current"),
    (("current", "weather"), "weather_current"),
    (("show", "forecast"), "weather_forecast"),
    (("will", "rain"), "weather_current"),
    (("is", "rain"), "weather_current"),
    (("going", "rain"), "weather_current"),
    (("more", "nearby"), "maps_search_places"),
    (("places", "nearby"), "maps_search_places"),
    (("search", "places"), "maps_search_places"),
    (("get", "directions"), "maps_get_directions"),
    (("directions", "there"), "maps_get_directions"),
    # Trip planning (route + traffic + weather + leave-by) must beat the plain
    # directions/place-search rules below: "take me to the office" is a plan,
    # not a bare A→B distance lookup. Kept to specific trip phrasings so it
    # doesn't steal "directions from A to B" or "how far is X".
    # "I'm going to X" / "headed to X" must beat calendar activity-title create.
    (("i'm", "going", "to"), "travel_plan_trip"),
    (("i", "am", "going", "to"), "travel_plan_trip"),
    (("im", "going", "to"), "travel_plan_trip"),
    (("headed", "to"), "travel_plan_trip"),
    (("heading", "to"), "travel_plan_trip"),
    (("travelling", "to"), "travel_plan_trip"),
    (("traveling", "to"), "travel_plan_trip"),
    (("on", "my", "way", "to"), "travel_plan_trip"),
    (("take", "me", "to"), "travel_plan_trip"),
    (("navigate",), "travel_plan_trip"),
    (("commute",), "travel_plan_trip"),
    (("should", "i", "leave"), "travel_plan_trip"),
    (("when", "to", "leave"), "travel_plan_trip"),
    (("time", "to", "leave"), "travel_plan_trip"),
    (("leave", "for"), "travel_plan_trip"),
    (("plan", "travel"), "travel_plan_trip"),
    (("plan", "my", "trip"), "travel_plan_trip"),
    (("plan", "my", "day"), "travel_plan_trip"),
    (("reach", "before"), "travel_plan_trip"),
    (("reach", "on", "time"), "travel_plan_trip"),
    (("can", "i", "reach"), "travel_plan_trip"),
    (("get", "there"), "travel_plan_trip"),
    (("how", "long", "to"), "travel_plan_trip"),
    (("nearby",), "maps_search_places"),
    (("near", "me"), "maps_search_places"),
    (("places",), "maps_search_places"),
    # "find coffee shops near X" / "restaurants around Y" -- place search. These
    # sit after the calendar/task/gmail rules, so they only fire when nothing
    # more specific matched.
    (("near",), "maps_search_places"),
    (("around",), "maps_search_places"),
    (("distance",), "maps_get_directions"),
    (("directions",), "maps_get_directions"),
    (("how", "far"), "maps_get_directions"),
    (("route",), "maps_get_directions"),
    (("where", "am", "i"), "maps_reverse_geocode"),
    (("my", "location"), "maps_reverse_geocode"),
    (("current", "location"), "maps_reverse_geocode"),
    # Explicit coordinates → reverse geocode ("What address is at latitude
    # 12.97 and longitude 77.59?"). Must beat place-search "near"/"around".
    (("latitude", "longitude"), "maps_reverse_geocode"),
    (("address", "latitude"), "maps_reverse_geocode"),
    (("address", "longitude"), "maps_reverse_geocode"),
]


# Recall/aggregate questions answered from the synced knowledge base rather than
# a live connector call. Deterministic floor under the (optional) LLM router —
# see collect_service._detect_tool. Deliberately recall-shaped so they never
# steal an action ("send…", "cancel…") or a live "latest" lookup.
# Mail/message words (recall about email, across any connected provider).
_MAILWORD = r"(mail|mails|e-?mail|e-?mails|message|messages|inbox|correspondence)"

_KNOWLEDGE_PATTERNS = [
    # Person/topic recall.
    re.compile(r"\bwhat did .+ (ask|say|send|want|need|request|tell)", re.I),
    re.compile(r"\b(show|tell) me everything about .+", re.I),
    re.compile(r"\beverything (about|regarding|on) .+", re.I),
    re.compile(r"\bhave i heard (back )?from .+", re.I),
    re.compile(r"\bwhat.* did i (get|receive) from .+", re.I),
    re.compile(r"\bsummar(ise|ize) .*(emails?|messages?|conversations?|threads?|meetings?) (with|from) .+", re.I),
    re.compile(r"\bwhen did .+ (email|message|write|contact|send|mention)", re.I),
    re.compile(r"\bremind me what .+ (said|asked|sent|wanted)", re.I),
    re.compile(r"\bcatch me up on .+", re.I),
    re.compile(r"\bwhat do i know about .+", re.I),
    # Mail/message recall (answer WITH context from the knowledge base). Anchored
    # on interrogative/recall lead-ins so they never match an action such as
    # "send an email to Sarah".
    re.compile(rf"\bwhat\b.*\b{_MAILWORD}\b", re.I),          # "what mails/emails do I have"
    re.compile(rf"\b(show|list|read|summar(ise|ize))\b.*\bmy\b.*\b{_MAILWORD}\b", re.I),  # "show my emails"
    re.compile(rf"\b{_MAILWORD}\b.*\bfrom\b .+", re.I),        # "messages from Microsoft"
    re.compile(r"\bwhat do i have from\b .+", re.I),           # "what do I have from Microsoft"
]

# "Latest/newest/refresh"-style cues mean the user wants live data — never answer
# those from the (possibly stale) knowledge base.
_LATEST_CUES = re.compile(r"\b(latest|newest|just now|right now|any new|refresh|unread)\b", re.I)


def knowledge_query_match(text: str) -> bool:
    """True when the message is a recall/aggregate question best answered from the
    knowledge base (and carries no explicit 'latest' cue)."""
    text = text or ""
    if _LATEST_CUES.search(text):
        return False
    return any(p.search(text) for p in _KNOWLEDGE_PATTERNS)


def _clean_location(raw: str) -> str | None:
    return location.clean_place_text(raw)


def _extract_params(tool: str, text: str) -> dict:
    params: dict = {}
    if tool in ("gmail_search_messages", "gmail_count_messages"):
        params["query"] = gmail_query.build_gmail_query(text)
    elif tool == "onenote_search_pages":
        params["query"] = text
    elif tool == "maps_search_places":
        m = re.search(r"(?:near|nearby|around)\s+(.+)", text, re.I)
        params["query"] = (m.group(1).strip() if m else text)
    elif tool == "maps_get_directions":
        m = re.search(r"(?:from|between)\s+(.+?)\s+(?:to|and)\s+(.+)", text, re.I)
        if m:
            params["origin"] = m.group(1).strip()
            params["destination"] = m.group(2).strip()
    elif tool == "maps_reverse_geocode":
        # Prefer named latitude/longitude; fall back to a bare "lat,lng" pair.
        m = re.search(
            r"(?:latitude|lat)\s*[:=]?\s*(-?\d+(?:\.\d+)?)"
            r"[^\d\-]+"
            r"(?:longitude|long|lng|lon)\s*[:=]?\s*(-?\d+(?:\.\d+)?)",
            text, re.I,
        )
        if not m:
            m = re.search(
                r"(-?\d{1,2}\.\d{2,})\s*[,/\s]\s*(-?\d{1,3}\.\d{2,})",
                text,
            )
        if m:
            params["location"] = f"{m.group(1)},{m.group(2)}"
    elif tool == "travel_plan_trip":
        # Pull the destination out of "take me to X" / "I'm going to X" /
        # "leave for X" / "how long to X". Origin defaults to the user's live
        # location downstream, so we only extract the destination here.
        from app.automation import destination_travel
        dest = destination_travel.extract_destination_phrase(text)
        if dest:
            params["destination"] = dest
    elif tool in ("weather_current", "weather_hourly", "weather_forecast"):
        # Prefer "Bengaluru weather …" (city before the noun) over "weather for
        # mid-morning" which wrongly captures a time phrase as the place.
        # Never treat sentence lead-ins ("How is the", "Can you tell me the") as
        # cities — clean_place_text rejects filler-only phrases.
        loc = None
        before = re.search(
            r"\b([A-Za-z][A-Za-z .'-]{1,40}?)\s+(?:weather|forecast|temperature)\b",
            text, re.I,
        )
        if before:
            cand = _clean_location(before.group(1))
            if cand:
                cand = re.sub(
                    r"^(?:give\s+me\s+)?(?:the\s+)?", "", cand, flags=re.I
                ).strip() or None
                # Strip left a filler-only remnant ("How is" after dropping "the").
                cand = _clean_location(cand) if cand else None
            if cand and not location.is_here_token(cand):
                loc = cand
        if not loc:
            m = re.search(
                r"(?:weather|forecast|temperature)\b.*?\b(?:in|at|for)\s+(.+)",
                text, re.I,
            )
            if m:
                loc = _clean_location(m.group(1))
        if location.message_wants_current_location(text):
            # Explicit "my location" / "here" beats a named place and any prior
            # weather city carried in conversation state.
            params["location"] = "my location"
        elif loc:
            params["location"] = loc
        # Temporal cues → hours/days/scope/focus (orchestration also remaps tool).
        scope = location.weather_time_scope(text)
        for key in ("hours", "days", "scope", "focus"):
            if scope.get(key) is not None:
                params[key] = scope[key]
    elif tool == "tasks_create_task":
        # "add a task buy groceries due friday" -> title "Buy groceries".
        m = re.search(r"\b(?:task|todo|to-do)\b[:\s]+(.+)$", text, re.I)
        if m:
            name = re.sub(r"^to\s+", "", m.group(1).strip(" :.-"), flags=re.I)
            # The create schema collects only a title; drop a trailing "due …" clause.
            name = re.split(r"\s+\bdue\b\s+", name, maxsplit=1, flags=re.I)[0].strip()
            if name:
                params["title"] = name[0].upper() + name[1:]
    elif tool == "tasks_update_task":
        # "rename <old> to <new>" / "change <old> task to <new>".
        m = re.search(r"\b(?:rename|update|edit|change)\b\s+(.+?)\s+to\s+(.+)$", text, re.I)
        if m:
            title = _task_title(m.group(1))
            if title:
                params["title"] = title
            params["newTitle"] = _task_title(m.group(2)) or m.group(2).strip()
    elif tool in ("tasks_complete_task", "tasks_delete_task"):
        if tool == "tasks_complete_task" and is_bulk_task_complete(text):
            params["complete_all"] = True
        else:
            title = _task_title(text)
            if title:
                params["title"] = title
    return params


# "mark everything/all as done", "complete all", "mark them all done".
_BULK_TASK_COMPLETE_RE = re.compile(
    r"\b(?:"
    r"(?:mark|set|tick)\s+(?:(?:them|they|those|these)\s+)?(?:all|everything)\s+"
    r"(?:as\s+)?(?:done|complete|completed|finished)|"
    r"(?:mark|set|tick)\s+all\s+(?:(?:my|the)\s+)?(?:tasks?|to-?dos?)\s+"
    r"(?:as\s+)?(?:done|complete|completed|finished)|"
    r"(?:complete|finish|done)\s+(?:(?:them|they|those|these)\s+)?(?:all|everything)"
    r"(?:\s+(?:(?:my|the)\s+)?(?:tasks?|to-?dos?))?"
    r")\b",
    re.I,
)

# Mark-all-read / archive-all-mail — no write capability exists (Gmail is
# read-only; Outlook Mail has send only). Detected so we refuse clearly
# instead of re-running list_unread.
_BULK_MAIL_MUTATE_RE = re.compile(
    r"\b(?:"
    r"(?:mark|set)\s+(?:(?:them|they|those|these)\s+)?(?:all|everything)\s+(?:as\s+)?(?:read|seen)|"
    r"(?:mark|set)\s+all\s+(?:(?:my|the)\s+)?(?:e-?mails?|mails?|messages?|unread)\s+"
    r"(?:as\s+)?(?:read|seen)|"
    r"(?:archive|clear|dismiss)\s+(?:(?:them|they|those|these)\s+)?(?:all|everything)"
    r"\s+(?:(?:my|the)\s+)?(?:e-?mails?|mails?|messages?|unread)|"
    r"(?:archive|clear|dismiss)\s+(?:(?:my|the)\s+)?(?:all\s+)?(?:unread\s+)?"
    r"(?:e-?mails?|mails?|messages?)"
    r")\b",
    re.I,
)

# "archive/clear/dismiss all" with no mail noun — only claim with prior mail
# context (see collect_service), never steal calendar/task clears.
_BULK_MAIL_AMBIGUOUS_RE = re.compile(
    r"\b(?:archive|clear|dismiss)\s+(?:(?:them|they|those|these)\s+)?(?:all|everything)\b",
    re.I,
)

_BULK_TITLE_TOKENS = frozenset({
    "all", "everything", "them", "those", "these", "they", "them all",
    "all of them", "all tasks", "every task", "every",
})


def is_bulk_task_complete(text: str) -> bool:
    """True for 'mark everything/all as done' / 'complete all' style asks."""
    return bool(_BULK_TASK_COMPLETE_RE.search(text or ""))


def is_bulk_mail_mutate(text: str) -> bool:
    """True for 'mark all as read' / 'archive all emails' style asks."""
    return bool(_BULK_MAIL_MUTATE_RE.search(text or ""))


def is_bulk_mail_ambiguous(text: str) -> bool:
    """True for bare 'archive/clear/dismiss all' (needs prior mail context)."""
    if is_bulk_task_complete(text) or is_bulk_mail_mutate(text):
        return False
    return bool(_BULK_MAIL_AMBIGUOUS_RE.search(text or ""))


def classify_bulk_followup(text: str) -> str | None:
    """Domain-agnostic bulk follow-up: ``task_complete``, ``mail_mutate``, or None.

    Callers bind to a prior result set / refuse unsupported writes — never
    fall through to the same list/count reply.
    """
    if is_bulk_task_complete(text):
        return "task_complete"
    if is_bulk_mail_mutate(text):
        return "mail_mutate"
    return None


def is_bulk_task_title(title: str | None) -> bool:
    """True when a resolved 'title' is really a bulk quantifier, not a name."""
    low = " ".join((title or "").lower().split())
    return bool(low) and low in _BULK_TITLE_TOKENS


_TASK_STOPWORDS = re.compile(
    r"\b(complete|completed|finish|finished|mark|tick|done|delete|remove|rename|update|"
    r"edit|change|task|tasks|the|my|a|an|as|to|please|off|list|can|you|"
    r"everything|all|them|those|these|they|of|every)\b",
    re.I,
)


def _task_title(text: str) -> str | None:
    """Strip command/filler words, leaving the task's name (best-effort)."""
    if is_bulk_task_complete(text):
        return None
    title = " ".join(_TASK_STOPWORDS.sub(" ", text or "").split()).strip() or None
    return None if is_bulk_task_title(title) else title


def route(text: str, limit: int = 3) -> dict:
    lowered = (text or "").lower()
    suggestions = []
    seen = set()
    for rule in _RULES:
        keywords, tool = rule[0], rule[1]
        excludes = rule[2] if len(rule) > 2 else ()
        if any(x in lowered for x in excludes):
            continue
        if all(k in lowered for k in keywords) and tool not in seen:
            seen.add(tool)
            suggestions.append({
                "tool": tool,
                "matched_keywords": list(keywords),
                "params": _extract_params(tool, text),
            })
        if len(suggestions) >= limit:
            break
    return {
        "instruction": text,
        "suggestions": suggestions,
        "matched": bool(suggestions),
    }
