"""Friendly conversational replies for messages that aren't automations.

When the intent router can't map a message to any tool, that message is one of
two things: light small talk — a greeting, a thanks, a "how are you", or a
"what can you do" — that any normal chat assistant would simply answer, or an
off-topic request the assistant genuinely can't help with. This module tells the
two apart and returns a friendly reply for each, so the automation page behaves
like a chatbot (greet back, then nudge toward what it does) instead of dead-
ending on the same "couldn't match" line for everything.

Deterministic and dependency-free (no LLM) so the behaviour is predictable and
the tests stay stable. It runs only after the intent router has already failed
to find a tool, which is what keeps the greeting keywords from stealing real
requests (e.g. "hi, add a calendar event" routes to the calendar first).
"""
from __future__ import annotations

import re

# One reusable summary of what the assistant can actually do, kept in sync with
# the tools exposed by ``intent_router``.
CAPABILITIES = (
    "I can add calendar events, set up Google Meet meetings, check what's on your "
    "schedule, search and read your email (including attachments), manage tasks "
    "and contacts, and look up the weather or directions."
)

_GREETING_REPLY = (
    'Hello! 👋 Lovely to see you. I\'m your personal assistant — just tell me '
    'what you\'d like to sort out, like "pop a swim in for tomorrow", "check my '
    'unread emails", or "what have I got on today?".'
)
_THANKS_REPLY = "You're very welcome! 😊 Is there anything else I can help you with?"
_FAREWELL_REPLY = "Cheerio! 👋 Do pop back whenever you need a hand with anything."
_HOWAREYOU_REPLY = (
    "I'm very well, thank you for asking! 😊 Ready whenever you are — what "
    "would you like to organise?"
)
_CAPABILITIES_REPLY = (
    "Happy to help! " + CAPABILITIES + " Just tell me what you'd like to do — "
    'for example "add something to my calendar", "what emails do I have from '
    'Taj", or "what have I got on today?".'
)
_OFFTOPIC_REPLY = (
    "I'm ever so sorry, I can't help with that one — I look after your calendar, "
    "email, tasks and the like rather than general questions. Here's what I can "
    "do: " + CAPABILITIES + " What would you like to get sorted?"
)

# Features that work without a server API key (Google-account/OAuth based), used
# when an API-key feature (Maps/Weather) isn't configured on this server.
_AVAILABLE_FEATURES = (
    "I can check your calendar and add events, set up Google Meet meetings, "
    "search and read your email, and manage your tasks and contacts."
)
# Friendly names for the API-key services that can be turned off server-side.
_FEATURE_NAMES = {"maps": "Maps and directions", "weather": "Weather lookups"}


def unavailable_reply(connector_key: str = "") -> str:
    """A friendly note for a matched feature that isn't set up on this server.

    Explains it can't run right now, then lists the features that DO work and
    suggests concrete next steps — so the user is never left at a dead end.
    """
    feature = _FEATURE_NAMES.get(connector_key)
    lead = (
        f"{feature} aren't set up on this server yet"
        if feature
        else "that feature isn't set up on this server yet"
    )
    return (
        "I'm afraid I can't do that one just now — " + lead + ". But here's what "
        "I can help with: " + _AVAILABLE_FEATURES + " Shall I fetch your unread "
        "mail, pop something in your calendar, or set up a Google Meet?"
    )

# Whole-word greetings/thanks/farewells matched against the message's tokens, so
# "hi" fires but "high" does not.
_GREETING_WORDS = {
    "hi", "hii", "hiii", "hey", "heya", "hiya", "hello", "helo", "hullo",
    "yo", "howdy", "sup", "greetings", "hola", "namaste",
}
_THANKS_WORDS = {"thanks", "thankyou", "thx", "thankz", "ty", "cheers"}
_FAREWELL_WORDS = {"bye", "goodbye", "cya", "later"}
_CAPABILITY_WORDS = {"help", "capabilities", "commands", "options", "features"}

# Multi-word cues matched as substrings of the normalised message.
_GREETING_PHRASES = (
    "good morning", "good afternoon", "good evening", "good day",
    "hey there", "hi there", "hello there", "whats up", "what's up",
)
_THANKS_PHRASES = (
    "thank you", "thanks a lot", "many thanks", "appreciate it",
    "much appreciated",
)
_FAREWELL_PHRASES = (
    "good bye", "see you", "see ya", "catch you later", "talk later",
    "good night", "goodnight",
)
_HOWAREYOU_PHRASES = (
    "how are you", "how are u", "how r u", "how's it going", "hows it going",
    "how is it going", "how do you do", "how are things", "how you doing",
)

# A user naming their own state (overwhelmed, exhausted, forgetful) isn't a
# tool request -- it's a moment to be supportive first, then offer to help
# reorganise, not to just say "I couldn't match that."
_STRESS_PHRASES = (
    "overwhelmed", "too busy", "so busy", "swamped", "too many meetings",
    "too much going on", "can't keep up", "cant keep up",
)
_STRESS_REPLY = (
    "That does sound like rather a lot. I'd be glad to help you reorganise your "
    "day — shall I look for anything that could be moved or shortened?"
)
_TIRED_PHRASES = ("i'm tired", "im tired", "i am tired", "so tired", "exhausted", "burnt out", "burned out")
_TIRED_REPLY = "You've got a busy day on. Would you like me to find a spot for a little break?"
_FORGOT_PHRASES = ("i forgot", "i totally forgot", "forgot about", "slipped my mind")
_FORGOT_REPLY = "No worries at all — I can help you get the rest of your day in order. What's on your mind?"
_CAPABILITY_PHRASES = (
    "what can you do", "what can u do", "what do you do", "who are you",
    "what are you", "what is this", "what's this", "how do you work",
    "how does this work", "can you help", "your capabilities",
)

# A bare "no"/"ok"/"never mind" with nothing pending isn't a real question for
# the LLM offtopic fallback to answer -- it's just the user closing out the
# exchange. Caught here, deterministically, so it never reaches that uncertain
# free-form call (see collect_service._detect_tool's caller: `kind ==
# "offtopic"` is the only kind that goes on to try chat_reply/context_reply).
_ACKNOWLEDGMENT_WORDS = {
    "no", "nah", "nope", "naa", "ok", "okay", "kk", "alright", "fine",
    "nvm", "yes", "yeah", "yep", "sure",
}
_ACKNOWLEDGMENT_PHRASES = (
    "never mind", "nevermind", "not now", "no thanks", "no thank you",
    "thats all", "that's all", "thats fine", "that's fine", "its fine", "it's fine",
)


def reply(message: str) -> dict:
    """Classify a message that matched no tool and return a friendly reply.

    Always returns ``{"kind": <str>, "message": <str | None>}``. ``kind`` is one
    of ``greeting``/``thanks``/``farewell``/``howareyou``/``capabilities`` for
    small talk, ``acknowledgment`` for a bare "no"/"ok"/"never mind" with
    nothing left to do (``message`` is ``None`` here — deliberately left for
    the caller to fill in from config, e.g. ``CHAT_ACKNOWLEDGMENT_REPLY``,
    rather than hard-coded in this module), or ``offtopic`` for anything else.
    """
    normalised = re.sub(r"[^a-z0-9\s']", " ", (message or "").lower())
    normalised = re.sub(r"\s+", " ", normalised).strip()
    tokens = set(normalised.split())

    def has_phrase(phrases) -> bool:
        return any(p in normalised for p in phrases)

    # Order matters: check the most specific/informative intents first so a
    # message like "hi, what can you do?" is answered with the capabilities.
    if has_phrase(_CAPABILITY_PHRASES) or (tokens & _CAPABILITY_WORDS):
        return {"kind": "capabilities", "message": _CAPABILITIES_REPLY}
    if has_phrase(_HOWAREYOU_PHRASES):
        return {"kind": "howareyou", "message": _HOWAREYOU_REPLY}
    if has_phrase(_THANKS_PHRASES) or (tokens & _THANKS_WORDS):
        return {"kind": "thanks", "message": _THANKS_REPLY}
    if has_phrase(_FAREWELL_PHRASES) or (tokens & _FAREWELL_WORDS):
        return {"kind": "farewell", "message": _FAREWELL_REPLY}
    if has_phrase(_GREETING_PHRASES) or (tokens & _GREETING_WORDS):
        return {"kind": "greeting", "message": _GREETING_REPLY}
    if has_phrase(_STRESS_PHRASES):
        return {"kind": "stress", "message": _STRESS_REPLY}
    if has_phrase(_TIRED_PHRASES):
        return {"kind": "tired", "message": _TIRED_REPLY}
    if has_phrase(_FORGOT_PHRASES):
        return {"kind": "forgot", "message": _FORGOT_REPLY}
    # A bare acknowledgment (every token is one of these words, or an exact
    # phrase like "never mind") -- not "no, I want to add an event", which has
    # real content beyond the acknowledgment and must still fall through.
    if tokens and (tokens <= _ACKNOWLEDGMENT_WORDS or has_phrase(_ACKNOWLEDGMENT_PHRASES)):
        return {"kind": "acknowledgment", "message": None}
    return {"kind": "offtopic", "message": _OFFTOPIC_REPLY}
