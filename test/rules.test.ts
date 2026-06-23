import assert from "node:assert/strict";
import test from "node:test";
import { buildAutomationPlan, detectEventType, planFromText } from "../src/automation/rules.js";

test("detects birthday events", () => {
  assert.equal(detectEventType({ title: "Aisha birthday" }), "birthday");
});

test("birthday with party details plans a restaurant reservation", () => {
  const plan = buildAutomationPlan({
    title: "Aisha birthday dinner",
    allDayDate: "2026-07-10",
    partySize: 6,
    city: "Mumbai"
  });

  assert.equal(plan.eventType, "birthday");
  assert.ok(plan.actions.some((action) => action.type === "birthday_reminder"));
  assert.ok(plan.actions.some((action) => action.type === "restaurant_reservation" && action.requiresConfirmation));
});

test("hotel meeting plans table booking when details are present", () => {
  const plan = buildAutomationPlan({
    title: "Hotel meeting with vendor",
    start: "2026-07-12T19:00:00+05:30",
    end: "2026-07-12T20:00:00+05:30",
    partySize: 4,
    city: "Delhi"
  });

  assert.equal(plan.eventType, "hotel_meeting");
  assert.ok(plan.actions.some((action) => action.type === "restaurant_reservation"));
});

test("text fallback extracts basic planning hints", () => {
  const result = planFromText("Book dinner for 5 people in Pune on 2026-07-20 at 19:30 Italian food.", "Asia/Kolkata");

  assert.equal(result.context.partySize, 5);
  assert.equal(result.context.city, "Pune");
  assert.equal(result.context.cuisine, "italian");
  assert.equal(result.plan.eventType, "restaurant_meeting");
});
