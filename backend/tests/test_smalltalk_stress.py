"""User stress detection: "I'm overwhelmed"/"I'm tired"/"I forgot" aren't tool
requests, but they're not generic off-topic chatter either -- TALO should
notice and offer something supportive, per the spec's user-stress-detection
guidance. Runs through the same no-tool-matched fallback as other smalltalk.
"""
from app.automation import smalltalk


def test_overwhelmed_offers_to_reorganise():
    for phrase in ("I'm overwhelmed", "I have too many meetings", "so busy today"):
        result = smalltalk.reply(phrase)
        assert result["kind"] == "stress", phrase
        assert "reorganise" in result["message"]


def test_tired_offers_a_break():
    for phrase in ("I'm tired", "im tired", "so tired today"):
        result = smalltalk.reply(phrase)
        assert result["kind"] == "tired", phrase
        assert "break" in result["message"]


def test_forgot_is_reassuring_not_a_dead_end():
    result = smalltalk.reply("oh no, I forgot")
    assert result["kind"] == "forgot"
    assert "no worries" in result["message"].lower()


def test_unrelated_message_still_falls_through_to_offtopic():
    result = smalltalk.reply("what's the capital of France")
    assert result["kind"] == "offtopic"
