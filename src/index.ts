#!/usr/bin/env node
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { z } from "zod/v4";
import { getSetupStatus, loadConfig } from "./config.js";
import { buildAutomationPlan, planFromText } from "./automation/rules.js";
import { executeAutomationPlan } from "./automation/providers.js";
import { CalendarService } from "./google/calendar.js";
import { CalendarEventInput, EventContext } from "./types.js";

const config = loadConfig();
const calendarService = new CalendarService(config);

const server = new McpServer({
  name: "google-calendar-automation",
  version: "1.0.0"
});

const reminderSchema = z.object({
  method: z.enum(["email", "popup"]).default("popup"),
  minutes: z.number().int().positive()
});

const eventTypeSchema = z.enum(["birthday", "restaurant_meeting", "hotel_meeting", "meeting", "personal", "general"]);

const eventContextSchema = {
  title: z.string().min(1).describe("Event title."),
  eventType: eventTypeSchema.optional().describe("Optional known event type. If omitted, the server detects it from title/location/notes."),
  start: z.string().optional().describe("ISO date-time, for example 2026-07-01T19:00:00+05:30."),
  end: z.string().optional().describe("ISO date-time, for example 2026-07-01T20:00:00+05:30."),
  allDayDate: z.string().optional().describe("All-day date in YYYY-MM-DD format."),
  timezone: z.string().optional().describe("IANA timezone, for example Asia/Kolkata."),
  location: z.string().optional(),
  description: z.string().optional(),
  attendees: z.array(z.string().email()).optional(),
  partySize: z.number().int().positive().optional(),
  city: z.string().optional(),
  cuisine: z.string().optional(),
  budget: z.string().optional(),
  notes: z.string().optional()
};

const optionalEventContextSchema = {
  ...eventContextSchema,
  title: z.string().min(1).optional()
};

function jsonResult(data: unknown) {
  return {
    content: [
      {
        type: "text" as const,
        text: JSON.stringify(data, null, 2)
      }
    ]
  };
}

function errorResult(error: unknown) {
  const message = error instanceof Error ? error.message : String(error);
  return {
    isError: true,
    content: [
      {
        type: "text" as const,
        text: message
      }
    ]
  };
}

function withAutomationDescription(description: string | undefined, plan: unknown, executions?: unknown) {
  const blocks = [
    description,
    "Automation plan:",
    JSON.stringify(plan, null, 2),
    executions ? "Automation execution:" : undefined,
    executions ? JSON.stringify(executions, null, 2) : undefined
  ].filter(Boolean);

  return blocks.join("\n\n");
}

function eventFromGoogleEvent(event: {
  summary?: string | null;
  start?: { date?: string | null; dateTime?: string | null; timeZone?: string | null } | null;
  end?: { date?: string | null; dateTime?: string | null; timeZone?: string | null } | null;
  location?: string | null;
  description?: string | null;
  attendees?: Array<{ email?: string | null }> | null;
}): EventContext {
  return {
    title: event.summary ?? "Calendar event",
    start: event.start?.dateTime ?? undefined,
    end: event.end?.dateTime ?? undefined,
    allDayDate: event.start?.date ?? undefined,
    timezone: event.start?.timeZone ?? config.defaults.timezone,
    location: event.location ?? undefined,
    description: event.description ?? undefined,
    attendees: event.attendees?.map((attendee) => attendee.email).filter((email): email is string => Boolean(email))
  };
}

function compactContext<T extends Record<string, unknown>>(input: T): Partial<T> {
  return Object.fromEntries(Object.entries(input).filter(([, value]) => value !== undefined)) as Partial<T>;
}

server.registerResource(
  "automation-policy",
  "automation://policy",
  {
    title: "Automation Policy",
    description: "Explains how this MCP server handles external actions.",
    mimeType: "text/plain"
  },
  async () => ({
    contents: [
      {
        uri: "automation://policy",
        text:
          "Google Calendar actions use your OAuth token. External bookings are dry-run by default. In webhook mode, actions marked requiresConfirmation are skipped unless confirmExternalActions=true. This protects you from accidental reservations, payments, or messages."
      }
    ]
  })
);

server.registerPrompt(
  "smart_calendar_event",
  {
    title: "Smart Calendar Event",
    description: "Turn a natural-language request into a calendar event plus safe automation steps.",
    argsSchema: {
      request: z.string(),
      timezone: z.string().optional()
    }
  },
  async ({ request, timezone }) => ({
    messages: [
      {
        role: "user",
        content: {
          type: "text",
          text: `Extract a calendar event and automation plan from this request.

Timezone: ${timezone ?? config.defaults.timezone}

Return concise JSON with:
- title
- eventType
- start
- end
- allDayDate
- location
- attendees
- partySize
- city
- cuisine
- automationNeeded
- questionsToAskBeforeExternalBooking

Request:
${request}`
        }
      }
    ]
  })
);

server.registerPrompt(
  "confirm_external_booking",
  {
    title: "Confirm External Booking",
    description: "Prepare a user confirmation message before sending booking requests.",
    argsSchema: {
      eventTitle: z.string(),
      actionJson: z.string()
    }
  },
  async ({ eventTitle, actionJson }) => ({
    messages: [
      {
        role: "user",
        content: {
          type: "text",
          text: `Create a short confirmation question before executing this external booking action for "${eventTitle}". Include the important details and ask for clear approval.

Action JSON:
${actionJson}`
        }
      }
    ]
  })
);

server.registerTool(
  "calendar_setup_status",
  {
    title: "Calendar Setup Status",
    description: "Check whether Google OAuth credentials, saved token, timezone, and automation mode are configured."
  },
  async () => jsonResult(getSetupStatus(config))
);

server.registerTool(
  "calendar_list_calendars",
  {
    title: "List Google Calendars",
    description: "List calendars visible to the authenticated Google account."
  },
  async () => {
    try {
      return jsonResult(await calendarService.listCalendars());
    } catch (error) {
      return errorResult(error);
    }
  }
);

server.registerTool(
  "calendar_list_events",
  {
    title: "List Calendar Events",
    description: "List upcoming or matching events from Google Calendar.",
    inputSchema: {
      calendarId: z.string().optional(),
      timeMin: z.string().optional().describe("ISO date-time. Defaults to now."),
      timeMax: z.string().optional().describe("ISO date-time."),
      query: z.string().optional(),
      maxResults: z.number().int().positive().max(100).default(20)
    }
  },
  async (input) => {
    try {
      return jsonResult(await calendarService.listEvents(input));
    } catch (error) {
      return errorResult(error);
    }
  }
);

server.registerTool(
  "calendar_create_event",
  {
    title: "Create Calendar Event",
    description: "Create a normal Google Calendar event.",
    inputSchema: {
      calendarId: z.string().optional(),
      title: z.string().min(1),
      start: z.string().optional(),
      end: z.string().optional(),
      allDayDate: z.string().optional(),
      timezone: z.string().optional(),
      location: z.string().optional(),
      description: z.string().optional(),
      attendees: z.array(z.string().email()).optional(),
      reminders: z.array(reminderSchema).optional(),
      sendUpdates: z.enum(["all", "externalOnly", "none"]).default("none")
    }
  },
  async (input) => {
    try {
      return jsonResult(await calendarService.createEvent(input));
    } catch (error) {
      return errorResult(error);
    }
  }
);

server.registerTool(
  "calendar_update_event",
  {
    title: "Update Calendar Event",
    description: "Patch an existing Google Calendar event.",
    inputSchema: {
      calendarId: z.string().optional(),
      eventId: z.string().min(1),
      title: z.string().optional(),
      start: z.string().optional(),
      end: z.string().optional(),
      allDayDate: z.string().optional(),
      timezone: z.string().optional(),
      location: z.string().optional(),
      description: z.string().optional(),
      attendees: z.array(z.string().email()).optional(),
      reminders: z.array(reminderSchema).optional(),
      sendUpdates: z.enum(["all", "externalOnly", "none"]).default("none")
    }
  },
  async ({ eventId, ...input }) => {
    try {
      return jsonResult(await calendarService.updateEvent(eventId, input));
    } catch (error) {
      return errorResult(error);
    }
  }
);

server.registerTool(
  "calendar_delete_event",
  {
    title: "Delete Calendar Event",
    description: "Delete a Google Calendar event.",
    inputSchema: {
      calendarId: z.string().optional(),
      eventId: z.string().min(1),
      sendUpdates: z.enum(["all", "externalOnly", "none"]).default("none")
    }
  },
  async ({ calendarId, eventId, sendUpdates }) => {
    try {
      return jsonResult(await calendarService.deleteEvent(calendarId, eventId, sendUpdates));
    } catch (error) {
      return errorResult(error);
    }
  }
);

server.registerTool(
  "calendar_find_free_slots",
  {
    title: "Find Free Calendar Slots",
    description: "Find open time slots using Google Calendar free/busy data.",
    inputSchema: {
      calendarId: z.string().optional(),
      timeMin: z.string(),
      timeMax: z.string(),
      durationMinutes: z.number().int().positive(),
      stepMinutes: z.number().int().positive().optional(),
      maxSlots: z.number().int().positive().max(50).default(10),
      timezone: z.string().optional(),
      workingHoursStart: z.string().optional().describe("HH:mm, for example 09:00."),
      workingHoursEnd: z.string().optional().describe("HH:mm, for example 18:00.")
    }
  },
  async (input) => {
    try {
      return jsonResult(await calendarService.findFreeSlots(input));
    } catch (error) {
      return errorResult(error);
    }
  }
);

server.registerTool(
  "calendar_create_birthday",
  {
    title: "Create Birthday Event",
    description: "Create a yearly all-day birthday event with reminders, and return an automation plan.",
    inputSchema: {
      calendarId: z.string().optional(),
      personName: z.string().min(1),
      date: z.string().describe("YYYY-MM-DD. The year can be birth year or the next birthday year."),
      timezone: z.string().optional(),
      notes: z.string().optional(),
      partySize: z.number().int().positive().optional(),
      city: z.string().optional(),
      cuisine: z.string().optional(),
      reminders: z.array(reminderSchema).optional()
    }
  },
  async (input) => {
    try {
      const event = await calendarService.createBirthday(input);
      const context: EventContext = {
        title: `${input.personName}'s birthday`,
        eventType: "birthday",
        allDayDate: input.date,
        timezone: input.timezone ?? config.defaults.timezone,
        notes: input.notes,
        partySize: input.partySize,
        city: input.city,
        cuisine: input.cuisine
      };
      const plan = buildAutomationPlan(context);
      return jsonResult({ event, automationPlan: plan });
    } catch (error) {
      return errorResult(error);
    }
  }
);

server.registerTool(
  "automation_plan_for_event",
  {
    title: "Plan Event Automation",
    description: "Detect event type and return safe automation actions without executing them.",
    inputSchema: eventContextSchema
  },
  async (context) => jsonResult(buildAutomationPlan(context))
);

server.registerTool(
  "automation_execute_for_event",
  {
    title: "Execute Event Automation",
    description: "Execute the automation plan for an event. In webhook mode, external actions require confirmExternalActions=true.",
    inputSchema: {
      calendarId: z.string().optional(),
      eventId: z.string().optional(),
      confirmExternalActions: z.boolean().default(false),
      ...optionalEventContextSchema
    }
  },
  async ({ calendarId, eventId, confirmExternalActions, ...contextInput }) => {
    try {
      let context: EventContext;
      if (eventId) {
        const googleEvent = await calendarService.getEvent(calendarId, eventId);
        context = { ...eventFromGoogleEvent(googleEvent), ...compactContext(contextInput) };
      } else {
        if (!contextInput.title) {
          throw new Error("Provide either eventId or title.");
        }
        context = contextInput as EventContext;
      }

      const plan = buildAutomationPlan(context);
      const executions = await executeAutomationPlan(plan, context, { confirmExternalActions, config });
      return jsonResult({ plan, executions });
    } catch (error) {
      return errorResult(error);
    }
  }
);

server.registerTool(
  "calendar_create_smart_event",
  {
    title: "Create Smart Calendar Event",
    description: "Create a Google Calendar event, generate automation actions, and optionally execute dry-run/webhook automation.",
    inputSchema: {
      calendarId: z.string().optional(),
      title: z.string().min(1),
      eventType: eventTypeSchema.optional(),
      start: z.string().optional(),
      end: z.string().optional(),
      allDayDate: z.string().optional(),
      timezone: z.string().optional(),
      location: z.string().optional(),
      description: z.string().optional(),
      attendees: z.array(z.string().email()).optional(),
      reminders: z.array(reminderSchema).optional(),
      sendUpdates: z.enum(["all", "externalOnly", "none"]).default("none"),
      partySize: z.number().int().positive().optional(),
      city: z.string().optional(),
      cuisine: z.string().optional(),
      budget: z.string().optional(),
      notes: z.string().optional(),
      executeAutomation: z.boolean().default(false),
      confirmExternalActions: z.boolean().default(false)
    }
  },
  async (input) => {
    try {
      const context: EventContext = {
        title: input.title,
        eventType: input.eventType,
        start: input.start,
        end: input.end,
        allDayDate: input.allDayDate,
        timezone: input.timezone ?? config.defaults.timezone,
        location: input.location,
        description: input.description,
        attendees: input.attendees,
        partySize: input.partySize ?? config.defaults.restaurantPartySize,
        city: input.city ?? config.defaults.restaurantCity,
        cuisine: input.cuisine,
        budget: input.budget,
        notes: input.notes
      };
      const plan = buildAutomationPlan(context);
      const eventInput: CalendarEventInput = {
        calendarId: input.calendarId,
        title: input.title,
        start: input.start,
        end: input.end,
        allDayDate: input.allDayDate,
        timezone: input.timezone ?? config.defaults.timezone,
        location: input.location,
        description: withAutomationDescription(input.description, plan),
        attendees: input.attendees,
        reminders: input.reminders,
        sendUpdates: input.sendUpdates
      };

      const event = await calendarService.createEvent(eventInput);
      const executions = input.executeAutomation
        ? await executeAutomationPlan(plan, context, {
            confirmExternalActions: input.confirmExternalActions,
            config
          })
        : [];

      if (event.id && executions.length > 0) {
        await calendarService.patchEventDescription(
          input.calendarId,
          event.id,
          withAutomationDescription(input.description, plan, executions)
        );
      }

      return jsonResult({ event, automationPlan: plan, automationExecutions: executions });
    } catch (error) {
      return errorResult(error);
    }
  }
);

server.registerTool(
  "ai_plan_event_from_text",
  {
    title: "AI Plan Event From Text",
    description: "Use MCP sampling, when the client supports it, to convert natural language into event details and automation suggestions.",
    inputSchema: {
      text: z.string().min(1),
      timezone: z.string().optional()
    }
  },
  async ({ text, timezone }) => {
    const fallback = planFromText(text, timezone ?? config.defaults.timezone);

    try {
      const response = await server.server.createMessage({
        messages: [
          {
            role: "user",
            content: {
              type: "text",
              text: `Return strict JSON only. Convert this request into calendar event fields and automation hints.

Use this shape:
{
  "title": "...",
  "eventType": "birthday | restaurant_meeting | hotel_meeting | meeting | personal | general",
  "start": "ISO date-time or null",
  "end": "ISO date-time or null",
  "allDayDate": "YYYY-MM-DD or null",
  "timezone": "${timezone ?? config.defaults.timezone}",
  "location": "... or null",
  "attendees": [],
  "partySize": number or null,
  "city": "... or null",
  "cuisine": "... or null",
  "notes": "..."
}

Request:
${text}`
            }
          }
        ],
        maxTokens: 900
      });

      const sampledText = response.content.type === "text" ? response.content.text : "";
      const sampled = JSON.parse(sampledText) as EventContext;
      return jsonResult({
        source: "sampling",
        context: sampled,
        automationPlan: buildAutomationPlan(sampled),
        fallback
      });
    } catch (error) {
      return jsonResult({
        source: "fallback-rules",
        reason: error instanceof Error ? error.message : String(error),
        ...fallback
      });
    }
  }
);

async function main() {
  const transport = new StdioServerTransport();
  await server.connect(transport);
  console.error("Google Calendar Automation MCP server running on stdio.");
}

main().catch((error) => {
  console.error("Server error:", error);
  process.exit(1);
});
