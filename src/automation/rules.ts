import { AutomationAction, AutomationPlan, EventContext, EventType } from "../types.js";

let actionCounter = 0;

function nextActionId(type: string): string {
  actionCounter += 1;
  return `${type}-${actionCounter}`;
}

function lower(value?: string): string {
  return value?.toLowerCase() ?? "";
}

export function detectEventType(context: EventContext): EventType {
  if (context.eventType) {
    return context.eventType;
  }

  const text = [context.title, context.location, context.description, context.notes].map(lower).join(" ");

  if (text.includes("birthday") || text.includes("bday")) {
    return "birthday";
  }

  if (text.includes("hotel") && (text.includes("meeting") || text.includes("dinner") || text.includes("lunch"))) {
    return "hotel_meeting";
  }

  if (
    text.includes("restaurant") ||
    text.includes("dinner") ||
    text.includes("lunch") ||
    text.includes("book a table") ||
    text.includes("reservation")
  ) {
    return "restaurant_meeting";
  }

  if (text.includes("meeting") || context.attendees?.length) {
    return "meeting";
  }

  if (text.includes("personal") || text.includes("family")) {
    return "personal";
  }

  return "general";
}

function restaurantPayload(context: EventContext): Record<string, unknown> {
  return {
    title: context.title,
    dateTime: context.start,
    endDateTime: context.end,
    city: context.city,
    locationHint: context.location,
    partySize: context.partySize,
    cuisine: context.cuisine,
    budget: context.budget,
    notes: context.notes ?? context.description
  };
}

function addRestaurantAction(actions: AutomationAction[], context: EventContext, reason: string) {
  actions.push({
    id: nextActionId("restaurant"),
    type: "restaurant_reservation",
    label: "Request a restaurant table booking",
    reason,
    requiresConfirmation: true,
    payload: restaurantPayload(context)
  });
}

function addManualAction(actions: AutomationAction[], label: string, reason: string, payload: Record<string, unknown>) {
  actions.push({
    id: nextActionId("manual"),
    type: "manual_task",
    label,
    reason,
    requiresConfirmation: false,
    payload
  });
}

export function buildAutomationPlan(context: EventContext): AutomationPlan {
  const eventType = detectEventType(context);
  const actions: AutomationAction[] = [];
  const notes: string[] = [];
  const hasBookingBasics = Boolean(context.partySize && (context.city || context.location));

  if (eventType === "birthday") {
    actions.push({
      id: nextActionId("birthday"),
      type: "birthday_reminder",
      label: "Prepare birthday reminder",
      reason: "Birthday events usually need a reminder for wishes, gifts, cake, or a celebration plan.",
      requiresConfirmation: false,
      payload: {
        title: context.title,
        date: context.allDayDate ?? context.start,
        reminderIdeas: ["send wishes", "buy gift", "plan cake or dinner"]
      }
    });

    if (hasBookingBasics) {
      addRestaurantAction(actions, context, "Birthday has party size and a city/location, so a celebration booking can be requested.");
    } else {
      addManualAction(actions, "Decide celebration details", "A birthday was detected, but party size or location is missing.", {
        needed: ["partySize", "city or location"]
      });
    }
  }

  if (eventType === "restaurant_meeting" || eventType === "hotel_meeting") {
    if (hasBookingBasics) {
      addRestaurantAction(
        actions,
        context,
        eventType === "hotel_meeting"
          ? "Hotel meeting detected; many hotel meetings need a table, cafe, or restaurant reservation."
          : "Restaurant or meal meeting detected with enough booking details."
      );
    } else {
      addManualAction(actions, "Collect booking details", "A booking-like event was detected, but party size or city/location is missing.", {
        needed: ["partySize", "city or location"],
        example: "partySize: 4, city: Mumbai, cuisine: Italian"
      });
    }
  }

  if ((eventType === "meeting" || eventType === "hotel_meeting") && context.attendees?.length) {
    actions.push({
      id: nextActionId("invite"),
      type: "send_invite_summary",
      label: "Prepare attendee summary",
      reason: "Meetings with attendees usually benefit from a short agenda and location summary.",
      requiresConfirmation: false,
      payload: {
        attendees: context.attendees,
        title: context.title,
        start: context.start,
        location: context.location
      }
    });
  }

  if (actions.length === 0) {
    addManualAction(actions, "No external automation needed", "This event does not match a booking or reminder rule yet.", {
      title: context.title
    });
  }

  if (actions.some((action) => action.requiresConfirmation)) {
    notes.push("External bookings require explicit confirmation before webhook mode sends anything.");
  }

  return {
    eventType,
    confidence: eventType === "general" ? 0.45 : 0.82,
    notes,
    actions
  };
}

export function planFromText(text: string, timezone: string): { context: EventContext; plan: AutomationPlan } {
  const partyMatch = text.match(/(\d+)\s*(people|persons|guests|pax|members)/i);
  const dateMatch = text.match(/\b(\d{4}-\d{2}-\d{2})\b/);
  const timeMatch = text.match(/\b(\d{1,2}:\d{2})\b/);
  const cityMatch = text.match(/\bin\s+([A-Za-z][A-Za-z\s-]{1,40}?)(?:\s+for|\s+at|\s+on|\.|,|$)/i);
  const cuisineMatch = text.match(/\b(indian|italian|chinese|japanese|thai|mexican|continental|vegan|vegetarian)\b/i);

  const date = dateMatch?.[1];
  const time = timeMatch?.[1];
  const start = date && time ? `${date}T${time.length === 4 ? `0${time}` : time}:00` : undefined;
  const title = text.split(/[.!?]/)[0]?.slice(0, 80).trim() || "Calendar event";

  const context: EventContext = {
    title,
    start,
    timezone,
    partySize: partyMatch ? Number(partyMatch[1]) : undefined,
    city: cityMatch?.[1]?.trim(),
    cuisine: cuisineMatch?.[1]?.toLowerCase(),
    notes: text
  };

  return {
    context,
    plan: buildAutomationPlan(context)
  };
}
