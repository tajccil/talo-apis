"""PR3 follow-up classifier — all nine categories + shadow no-op safety."""
from app.automation import follow_up_classifier as fuc


def test_all_nine_categories_reachable():
    cases = {
        "retrieval": "Search emails from Natalie",
        "analysis": "Which ones should I deal with first?",
        "refinement": "Only show human senders",
        "selection": "Open the second email",
        "inspection": "summarize it",
        "action": "add it to my calendar",
        "correction": "I meant the emails",
        "integration_switch": "actually check my calendar instead",
        "unrelated": "asdf qwer zxcv",
    }
    seen = set()
    for intent, phrase in cases.items():
        d = fuc.classify(
            phrase,
            active_source="gmail",
            has_active_result_set=True,
        )
        assert d.intent == intent, (phrase, d)
        seen.add(d.intent)
    assert seen == set(fuc.all_categories())


def test_show_more_is_refinement():
    d = fuc.classify("show more emails", has_active_result_set=True)
    assert d.intent == "refinement"


def test_shadow_compare_does_not_raise(app, caplog):
    import logging
    d = fuc.classify("Which should I read first?", has_active_result_set=True)
    with caplog.at_level(logging.INFO, logger="app.automation.follow_up_classifier"):
        fuc.shadow_compare(
            d,
            fuc.legacy_route_label(used_email_cache=True),
            config=app.config,
        )
    assert any("context_routing_shadow" in r.message for r in caplog.records)
