import { calendar_v3, google } from "googleapis";
import { AppConfig, loadConfig } from "../config.js";
import { CalendarEventInput, CalendarReminder } from "../types.js";
import { getAuthenticatedOAuthClient } from "./auth.js";

interface ListEventsInput {
  calendarId?: string;
  timeMin?: string;
  timeMax?: string;
  query?: string;
  maxResults?: number;
}

interface FreeSlotInput {
  calendarId?: string;
  timeMin: string;
  timeMax: string;
  durationMinutes: number;
  stepMinutes?: number;
  maxSlots?: number;
  timezone?: string;
  workingHoursStart?: string;
  workingHoursEnd?: string;
}

function addDays(date: string, days: number): string {
  const parsed = new Date(`${date}T00:00:00Z`);
  parsed.setUTCDate(parsed.getUTCDate() + days);
  return parsed.toISOString().slice(0, 10);
}

function toGoogleReminder(reminders?: CalendarReminder[]): calendar_v3.Schema$Event["reminders"] {
  if (!reminders?.length) {
    return undefined;
  }

  return {
    useDefault: false,
    overrides: reminders.map((reminder) => ({
      method: reminder.method,
      minutes: reminder.minutes
    }))
  };
}

function buildCreateEvent(input: CalendarEventInput): calendar_v3.Schema$Event {
  if (!input.allDayDate && (!input.start || !input.end)) {
    throw new Error("Provide either allDayDate or both start and end ISO date-times.");
  }

  const event: calendar_v3.Schema$Event = {
    summary: input.title,
    location: input.location,
    description: input.description,
    reminders: toGoogleReminder(input.reminders),
    recurrence: input.recurrence
  };

  if (input.attendees?.length) {
    event.attendees = input.attendees.map((email) => ({ email }));
  }

  if (input.allDayDate) {
    event.start = { date: input.allDayDate };
    event.end = { date: addDays(input.allDayDate, 1) };
  } else {
    event.start = { dateTime: input.start, timeZone: input.timezone };
    event.end = { dateTime: input.end, timeZone: input.timezone };
  }

  return event;
}

function buildPatchEvent(input: Partial<CalendarEventInput>): calendar_v3.Schema$Event {
  const event: calendar_v3.Schema$Event = {};

  if (input.title !== undefined) {
    event.summary = input.title;
  }
  if (input.location !== undefined) {
    event.location = input.location;
  }
  if (input.description !== undefined) {
    event.description = input.description;
  }
  if (input.reminders !== undefined) {
    event.reminders = toGoogleReminder(input.reminders);
  }
  if (input.recurrence !== undefined) {
    event.recurrence = input.recurrence;
  }
  if (input.attendees !== undefined) {
    event.attendees = input.attendees.map((email) => ({ email }));
  }

  if (input.allDayDate) {
    event.start = { date: input.allDayDate };
    event.end = { date: addDays(input.allDayDate, 1) };
  } else if (input.start || input.end) {
    if (!input.start || !input.end) {
      throw new Error("To update event time, provide both start and end.");
    }
    event.start = { dateTime: input.start, timeZone: input.timezone };
    event.end = { dateTime: input.end, timeZone: input.timezone };
  }

  return event;
}

function parseClock(value: string): number {
  const [hour, minute] = value.split(":").map(Number);
  if (!Number.isFinite(hour) || !Number.isFinite(minute)) {
    throw new Error(`Invalid time "${value}". Use HH:mm, for example 09:00.`);
  }
  return hour * 60 + minute;
}

function localMinutes(date: Date, timezone: string): number {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: timezone,
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23"
  }).formatToParts(date);

  const hour = Number(parts.find((part) => part.type === "hour")?.value ?? 0);
  const minute = Number(parts.find((part) => part.type === "minute")?.value ?? 0);
  return hour * 60 + minute;
}

function isInsideWorkingHours(
  start: Date,
  end: Date,
  timezone: string,
  workingHoursStart?: string,
  workingHoursEnd?: string
): boolean {
  if (!workingHoursStart || !workingHoursEnd) {
    return true;
  }

  const startLimit = parseClock(workingHoursStart);
  const endLimit = parseClock(workingHoursEnd);
  const startMinutes = localMinutes(start, timezone);
  const endMinutes = localMinutes(end, timezone);
  return startMinutes >= startLimit && endMinutes <= endLimit && startMinutes <= endMinutes;
}

function overlaps(start: number, end: number, busy: Array<{ start: number; end: number }>): boolean {
  return busy.some((busySlot) => start < busySlot.end && end > busySlot.start);
}

export class CalendarService {
  constructor(private readonly config: AppConfig = loadConfig()) {}

  private calendarId(calendarId?: string): string {
    return calendarId ?? this.config.google.defaultCalendarId;
  }

  private async client() {
    const auth = await getAuthenticatedOAuthClient(this.config);
    return google.calendar({ version: "v3", auth });
  }

  async listCalendars() {
    const calendar = await this.client();
    const response = await calendar.calendarList.list();
    return response.data.items ?? [];
  }

  async listEvents(input: ListEventsInput = {}) {
    const calendar = await this.client();
    const response = await calendar.events.list({
      calendarId: this.calendarId(input.calendarId),
      timeMin: input.timeMin ?? new Date().toISOString(),
      timeMax: input.timeMax,
      q: input.query,
      maxResults: input.maxResults ?? 20,
      singleEvents: true,
      orderBy: "startTime"
    });

    return response.data.items ?? [];
  }

  async getEvent(calendarId: string | undefined, eventId: string) {
    const calendar = await this.client();
    const response = await calendar.events.get({
      calendarId: this.calendarId(calendarId),
      eventId
    });
    return response.data;
  }

  async createEvent(input: CalendarEventInput) {
    const calendar = await this.client();
    const response = await calendar.events.insert({
      calendarId: this.calendarId(input.calendarId),
      sendUpdates: input.sendUpdates ?? "none",
      requestBody: buildCreateEvent(input)
    });

    return response.data;
  }

  async updateEvent(eventId: string, input: Partial<CalendarEventInput>) {
    const calendar = await this.client();
    const response = await calendar.events.patch({
      calendarId: this.calendarId(input.calendarId),
      eventId,
      sendUpdates: input.sendUpdates ?? "none",
      requestBody: buildPatchEvent(input)
    });

    return response.data;
  }

  async patchEventDescription(calendarId: string | undefined, eventId: string, description: string) {
    const calendar = await this.client();
    const response = await calendar.events.patch({
      calendarId: this.calendarId(calendarId),
      eventId,
      sendUpdates: "none",
      requestBody: { description }
    });
    return response.data;
  }

  async deleteEvent(calendarId: string | undefined, eventId: string, sendUpdates: "all" | "externalOnly" | "none" = "none") {
    const calendar = await this.client();
    await calendar.events.delete({
      calendarId: this.calendarId(calendarId),
      eventId,
      sendUpdates
    });
    return { deleted: true, eventId };
  }

  async createBirthday(input: {
    calendarId?: string;
    personName: string;
    date: string;
    timezone?: string;
    notes?: string;
    reminders?: CalendarReminder[];
  }) {
    return this.createEvent({
      calendarId: input.calendarId,
      title: `${input.personName}'s birthday`,
      allDayDate: input.date,
      timezone: input.timezone ?? this.config.defaults.timezone,
      description: input.notes,
      recurrence: ["RRULE:FREQ=YEARLY"],
      reminders:
        input.reminders ??
        [
          { method: "popup", minutes: 7 * 24 * 60 },
          { method: "popup", minutes: 24 * 60 }
        ]
    });
  }

  async findFreeSlots(input: FreeSlotInput) {
    const calendar = await this.client();
    const calendarId = this.calendarId(input.calendarId);
    const timezone = input.timezone ?? this.config.defaults.timezone;
    const response = await calendar.freebusy.query({
      requestBody: {
        timeMin: input.timeMin,
        timeMax: input.timeMax,
        timeZone: timezone,
        items: [{ id: calendarId }]
      }
    });

    const busy =
      response.data.calendars?.[calendarId]?.busy
        ?.filter((slot): slot is { start: string; end: string } => Boolean(slot.start && slot.end))
        .map((slot) => ({
          start: new Date(slot.start).getTime(),
          end: new Date(slot.end).getTime()
        })) ?? [];

    const durationMs = input.durationMinutes * 60_000;
    const stepMs = (input.stepMinutes ?? input.durationMinutes) * 60_000;
    const searchEnd = new Date(input.timeMax).getTime();
    const slots: Array<{ start: string; end: string }> = [];
    let cursor = new Date(input.timeMin).getTime();

    while (cursor + durationMs <= searchEnd && slots.length < (input.maxSlots ?? 10)) {
      const slotEnd = cursor + durationMs;
      const startDate = new Date(cursor);
      const endDate = new Date(slotEnd);

      if (
        !overlaps(cursor, slotEnd, busy) &&
        isInsideWorkingHours(startDate, endDate, timezone, input.workingHoursStart, input.workingHoursEnd)
      ) {
        slots.push({ start: startDate.toISOString(), end: endDate.toISOString() });
      }

      cursor += stepMs;
    }

    return {
      calendarId,
      timezone,
      searched: {
        timeMin: input.timeMin,
        timeMax: input.timeMax,
        durationMinutes: input.durationMinutes
      },
      busy,
      slots
    };
  }
}
