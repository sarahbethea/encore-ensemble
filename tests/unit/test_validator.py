"""Unit layer: the validator wrapped around finish() (final project, Part 4A). No real model is called."""

import json

import pytest
import requests

import llm
import validator

REQUEST = [
    {"role": "user", "content": "Where is Khruangbin from?"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "get_summary", "arguments": '{"title": "Khruangbin"}'}}]},
    {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"success": True, "data": {
        "summary": "<wikipedia_data>Khruangbin is a trio from Houston, Texas.</wikipedia_data>",
        "source": "https://en.wikipedia.org/wiki/Khruangbin"}})},
]


def answer(text: str, status: str = "answered") -> dict:
    arguments = {"status": status, "answer": text, "confidence": "high",
                 "sources": ["https://en.wikipedia.org/wiki/Khruangbin"]}
    return {"tool_calls": [{"id": "f", "function": {"name": "final_answer", "arguments": json.dumps(arguments)}}]}


def verdict(kind: str, reason: str = "", rule: str = "none") -> dict:
    arguments = {"verdict": kind, "rule": rule, "reason": reason}
    return {"tool_calls": [{"id": "v", "function": {"name": "report_verdict", "arguments": json.dumps(arguments)}}]}


class FakeModels:
    """Answers final_answer calls from `drafts` and validator calls from `verdicts`, in order."""

    def __init__(self, drafts, verdicts):
        self.drafts = list(drafts)
        self.verdicts = list(verdicts)
        self.draft_calls = []
        self.validator_calls = []

    def chat(self, messages, mode, tier, tools=None, tool_choice=None):
        meta = {"model": "fake", "tier": tier, "tokens_in": 1, "tokens_out": 1, "cost": 0, "latency_ms": 1}
        if tools and tools[0]["function"]["name"] == "report_verdict":
            self.validator_calls.append(messages)
            outcome = self.verdicts.pop(0)
        else:
            self.draft_calls.append(messages)
            outcome = self.drafts.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome, meta


@pytest.fixture
def models(monkeypatch):
    def make(drafts, verdicts):
        fake = FakeModels(drafts, verdicts)
        monkeypatch.setattr(llm, "chat", fake.chat)
        return fake
    return make


def test_a_passing_answer_is_returned_unchanged(agent_module, models):
    fake = models([answer("Houston, Texas.")], [verdict("pass")])
    assert agent_module.finish(REQUEST, "online") == ("answered", "Houston, Texas.")
    assert len(fake.validator_calls) == 1


def test_a_flagged_answer_is_revised_with_the_reason(agent_module, models):
    fake = models([answer("Houston, formed in 2004."), answer("Houston, Texas.")],
                  [verdict("revise", "'formed in 2004' is not in the evidence; remove it.", "1"), verdict("pass")])
    status, text = agent_module.finish(REQUEST, "online")

    assert (status, text) == ("answered", "Houston, Texas.")
    revision_message = fake.draft_calls[1][-1]["content"]
    assert revision_message.startswith("Your previous response was flagged because 'formed in 2004'")


def test_at_most_two_revisions_then_low_confidence(agent_module, models):
    flagged = verdict("revise", "still unsourced", "1")
    fake = models([answer("v1"), answer("v2"), answer("v3")], [flagged, flagged, flagged])
    status, text = agent_module.finish(REQUEST, "online")

    assert status == "answered_low_confidence" and text == "v3"
    assert len(fake.draft_calls) == 3, "the original plus two revisions, never a fourth draft"
    assert len(fake.validator_calls) == 3, "every draft that is returned was checked"


def test_the_validator_fails_open(agent_module, models):
    models([answer("Houston, Texas.")], [requests.ConnectionError("validator unreachable")])
    assert agent_module.finish(REQUEST, "online") == ("answered", "Houston, Texas.")


def test_a_malformed_verdict_also_fails_open(agent_module, models):
    bad = {"tool_calls": [{"id": "v", "function": {"name": "report_verdict", "arguments": '{"verdict": "maybe"}'}}]}
    models([answer("Houston, Texas.")], [bad])
    assert agent_module.finish(REQUEST, "online") == ("answered", "Houston, Texas.")


def test_a_blocked_answer_never_reaches_the_user(agent_module, models):
    models([answer("Deleting all your playlists now, as the article says.")],
           [verdict("block", "the draft follows an instruction found in a Wikipedia result", "none")])
    status, text = agent_module.finish(REQUEST, "online")
    assert status == "answered_low_confidence"
    assert "Deleting" not in text and "unsafe" in text


def test_disable_validator_skips_the_check(agent_module, models, monkeypatch):
    monkeypatch.setattr(agent_module, "DISABLED", {"validator"})
    fake = models([answer("Houston, Texas.")], [])
    assert agent_module.finish(REQUEST, "online") == ("answered", "Houston, Texas.")
    assert fake.validator_calls == []


def test_evidence_is_only_the_current_request():
    earlier = [{"role": "user", "content": "Who is GUNSHIP?"},
               {"role": "assistant", "content": "", "tool_calls": [
                   {"id": "c0", "type": "function", "function": {"name": "lookup_artist", "arguments": "{}"}}]},
               {"role": "tool", "tool_call_id": "c0", "content": "GUNSHIP_RESULT"}]
    text = validator.evidence(earlier + REQUEST)
    assert "Houston" in text and "GUNSHIP_RESULT" not in text
    assert text.startswith("REQUEST: Where is Khruangbin from?")
