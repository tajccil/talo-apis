"""Summary + suggestions for the full Daily Brief.

Both are composed DETERMINISTICALLY from the sections that were actually built —
no LLM, no fabrication. A clause appears only when its underlying data exists, so
the summary can never claim "3 meetings" the calendar doesn't contain, and every
suggestion is backed by a real signal (rain, traffic, an overdue task, an unread
important email, an imminent meeting).
"""
from __future__ import annotations

from app.brief.sections import calendar_section, email_section, reminders_section, tasks_section
from app.travel import travel_planner


def _fmt_clock(start, tz) -> str | None:
    dt = travel_planner._parse_dt(start)
    if dt is None:
        return None
    local = dt.astimezone(tz) if tz else dt
    try:
        return local.strftime("%-I:%M %p")
    except ValueError:  # pragma: no cover - platform strftime quirk
        return local.strftime("%H:%M")


def _events_clause(calendar: list[dict], tz) -> str | None:
    cal_counts = calendar_section.counts(calendar)
    active = cal_counts["active"]
    if active == 0:
        return "You have no meetings scheduled"
    plural = "meeting" if active == 1 else "meetings"
    clause = f"You have {active} {plural} today"
    first_timed = next(
        (e for e in calendar if not e.get("cancelled") and not e.get("all_day")), None
    )
    if first_timed:
        when = _fmt_clock(first_timed.get("start_time"), tz)
        title = (first_timed.get("title") or "").strip()
        if when and title:
            clause += f", starting with {title} at {when}"
        elif when:
            clause += f", the first at {when}"
    return clause


def _tasks_clause(tasks: list[dict]) -> str | None:
    c = tasks_section.counts(tasks)
    open_count = c["overdue"] + c["today"] + c["upcoming"] + c["pending"]
    if c["total"] == 0:
        return None
    if open_count == 0:
        return "all your tasks are done"
    if c["overdue"]:
        s = "s" if c["overdue"] != 1 else ""
        return f"{c['overdue']} task{s} overdue and {open_count} open in total"
    s = "s" if open_count != 1 else ""
    return f"{open_count} open task{s}"


def _email_clause(email_groups: list[dict]) -> str | None:
    c = email_section.counts(email_groups)
    if c["total"] == 0:
        return None
    s = "s" if c["total"] != 1 else ""
    return f"{c['total']} email{s} worth your attention"


def _reminders_clause(reminders: list[dict]) -> str | None:
    c = reminders_section.counts(reminders)
    if c["missed"]:
        s = "s" if c["missed"] != 1 else ""
        return f"{c['missed']} missed reminder{s}"
    if c["today"]:
        s = "s" if c["today"] != 1 else ""
        return f"{c['today']} reminder{s} due today"
    return None


def _join(clauses: list[str]) -> str:
    clauses = [c for c in clauses if c]
    if not clauses:
        return ""
    if len(clauses) == 1:
        return clauses[0] + "."
    return ", ".join(clauses[:-1]) + f", and {clauses[-1]}."


def build_summary(*, calendar, tasks, reminders, email_groups, weather, travel, tz) -> str:
    """One or two plain-English sentences capturing the day. Always non-empty."""
    lead = _events_clause(calendar, tz) or "Here's your day"
    tail = _join([_tasks_clause(tasks), _email_clause(email_groups), _reminders_clause(reminders)])
    parts = [lead + "." if not lead.endswith(".") else lead]
    if tail:
        # Lower-case the first word of the tail so it reads as one flowing summary.
        parts.append(tail[0].lower() + tail[1:] if tail else tail)

    weather_bit = (weather or {}).get("summary") if isinstance(weather, dict) else None
    if weather_bit:
        parts.append(str(weather_bit).strip())
    travel_bit = (travel or {}).get("summary") if isinstance(travel, dict) else None
    if travel_bit:
        parts.append(str(travel_bit).strip())
    return " ".join(p for p in parts if p).strip()


def build_suggestions(*, calendar, tasks, reminders, email_groups, weather, travel, now_local) -> list[str]:
    """Data-driven, deduped, capped suggestions. Order = most actionable first."""
    out: list[str] = []

    def add(text: str) -> None:
        if text and text not in out:
            out.append(text)

    # Weather-driven.
    if isinstance(weather, dict) and travel_planner._weather_is_wet(weather):
        add("Rain is likely today — keep an umbrella handy and allow extra travel time.")

    # Travel-driven (the plan already phrases leave-by + traffic advice).
    if isinstance(travel, dict):
        if travel.get("summary"):
            add(travel["summary"])
        for tip in travel.get("suggestions") or []:
            add(tip)

    # Overdue tasks.
    tcounts = tasks_section.counts(tasks)
    if tcounts["overdue"]:
        s = "s" if tcounts["overdue"] != 1 else ""
        add(f"Clear {tcounts['overdue']} overdue task{s} first.")

    # Missed reminders.
    rcounts = reminders_section.counts(reminders)
    if rcounts["missed"]:
        s = "s" if rcounts["missed"] != 1 else ""
        add(f"You have {rcounts['missed']} missed reminder{s} — catch up when you can.")

    # Important email awaiting a reply.
    ecounts = email_section.counts(email_groups)
    if ecounts["total"]:
        s = "s" if ecounts["total"] != 1 else ""
        add(f"Review {ecounts['total']} important email{s} in your inbox.")

    # Meeting prep for the next imminent located meeting.
    next_located = None
    for e in calendar:
        if e.get("cancelled") or e.get("all_day"):
            continue
        start = travel_planner._parse_dt(e.get("start_time"))
        if start is None or start < now_local:
            continue
        mins = (start - now_local).total_seconds() / 60
        if 0 <= mins <= 60:
            next_located = e
            break
    if next_located and (next_located.get("title") or "").strip():
        add(f"Prepare for {next_located['title'].strip()} — it's coming up soon.")

    # A gentle wellbeing nudge on a genuinely busy day.
    if calendar_section.counts(calendar)["active"] >= 5:
        add("Block a few minutes between meetings for a short break.")

    return out[:8]
