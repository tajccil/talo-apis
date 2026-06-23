export type EventType =
  | "birthday"
  | "restaurant_meeting"
  | "hotel_meeting"
  | "meeting"
  | "personal"
  | "general";

export type AutomationActionType =
  | "birthday_reminder"
  | "restaurant_reservation"
  | "meeting_preparation"
  | "send_invite_summary"
  | "manual_task";

export interface EventContext {
  title: string;
  eventType?: EventType;
  start?: string;
  end?: string;
  allDayDate?: string;
  timezone?: string;
  location?: string;
  description?: string;
  attendees?: string[];
  partySize?: number;
  city?: string;
  cuisine?: string;
  budget?: string;
  notes?: string;
}

export interface AutomationAction {
  id: string;
  type: AutomationActionType;
  label: string;
  reason: string;
  requiresConfirmation: boolean;
  payload: Record<string, unknown>;
}

export interface AutomationPlan {
  eventType: EventType;
  confidence: number;
  notes: string[];
  actions: AutomationAction[];
}

export interface AutomationExecutionResult {
  actionId: string;
  type: AutomationActionType;
  provider: "dry-run" | "webhook";
  status: "dry_run" | "sent" | "skipped" | "failed";
  message: string;
  requestId?: string;
  response?: unknown;
}

export interface CalendarReminder {
  method: "email" | "popup";
  minutes: number;
}

export interface CalendarEventInput {
  calendarId?: string;
  title: string;
  start?: string;
  end?: string;
  allDayDate?: string;
  timezone?: string;
  location?: string;
  description?: string;
  attendees?: string[];
  reminders?: CalendarReminder[];
  recurrence?: string[];
  sendUpdates?: "all" | "externalOnly" | "none";
}
