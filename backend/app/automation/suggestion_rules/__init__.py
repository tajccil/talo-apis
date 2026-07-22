"""Registered suggestion rule plugins (US-E4-API-2).

Explicit import list + a literal list, not filesystem/entry-point
auto-discovery -- the same "plugins register themselves" pattern already
used by ``app.integrations.google.registry.CONNECTOR_CLASSES`` and
``app.automation.intent_router._RULES``: small and inspectable, no
heavyweight plugin-loading machinery needed for a handful of rules. Adding a
new rule is one import + one line appended to ``REGISTERED_RULES``.

Empty for now (US-E4-API-2) -- real rules land in US-E4-API-3, stubs in
US-E4-API-5.
"""
from __future__ import annotations

from app.automation.suggestion_rules.base import SuggestionRule
from app.automation.suggestion_rules.calendar_schedule import CalendarScheduleRule
from app.automation.suggestion_rules.chat_stub import ChatStubRule
from app.automation.suggestion_rules.gift_reminder import GiftReminderRule
from app.automation.suggestion_rules.gmail_time_sensitive import GmailTimeSensitiveRule
from app.automation.suggestion_rules.groups_stub import GroupsStubRule
from app.automation.suggestion_rules.keep_stub import KeepStubRule
from app.automation.suggestion_rules.meet_upcoming import MeetUpcomingRule
from app.automation.suggestion_rules.news_stub import NewsStubRule
from app.automation.suggestion_rules.public_holiday import PublicHolidayRule
from app.automation.suggestion_rules.tasks_due import TasksDueRule
from app.automation.suggestion_rules.term_date import TermDateRule
from app.automation.suggestion_rules.travel_stub import TravelStubRule
from app.automation.suggestion_rules.travel_time import TravelTimeRule
from app.automation.suggestion_rules.weather_context import WeatherContextRule

# US-E4-API-3's live August MVP rules, plus US-E4-API-5's inert stubs for
# future sources (Chat/Groups/News/Keep/Travel — per
# docs/epics/E4-05-post-august-plugin-stubs-chat-groups-news-keep-travel.md).
# Order doesn't affect selection (the engine ranks all firing candidates),
# only which name wins tie-breaks.
REGISTERED_RULES: list[SuggestionRule] = [
    CalendarScheduleRule(),
    TravelTimeRule(),
    WeatherContextRule(),
    GiftReminderRule(),
    TasksDueRule(),
    MeetUpcomingRule(),
    GmailTimeSensitiveRule(),
    TermDateRule(),       # inert pending US-E8-API-1 -- see term_date.py
    PublicHolidayRule(),  # inert -- no holiday data source exists yet, see public_holiday.py
    ChatStubRule(),
    GroupsStubRule(),
    NewsStubRule(),
    KeepStubRule(),
    TravelStubRule(),
]
