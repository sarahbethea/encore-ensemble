"""Unit layer: Reflexion (final project, Part 2B). No real model is called."""

import json

import pytest
import requests

import llm
import reflexion

NO_ARTICLE = {"success": False, "data": None, "error_category": "resource",
              "error": "No Wikipedia articles found for 'Kruangbin' (or Wikipedia could not be reached)."}
SUMMARY = {"success": True, "data": {"summary": "a trio from Houston"}, "error": None, "error_category": None}


def reflection(n: int) -> dict:
    arguments = {"what_went_wrong": f"cause {n}", "try_instead": f"fix {n}"}
    return {"tool_calls": [{"id": "r", "function": {"name": "write_reflection", "arguments": json.dumps(arguments)}}]}


@pytest.fixture
def reflector(monkeypatch):
    """A fake cheap model for reflection calls. Returns the list of inputs it was given."""
    seen = []

    def chat(messages, mode, tier, tools=None, tool_choice=None):
        seen.append(messages[-1]["content"])
        meta = {"model": "fake", "tier": tier, "tokens_in": 1, "tokens_out": 1, "cost": 0, "latency_ms": 1}
        return reflection(len(seen)), meta

    monkeypatch.setattr(llm, "chat", chat)
    return seen


def new() -> reflexion.Reflections:
    return reflexion.Reflections("Where is Kruangbin from?", {"search_wikipedia", "lookup_artist"}, "online")


def test_a_resource_error_produces_a_tagged_reflection(reflector):
    state = new()
    state.observe("search_wikipedia", '{"query": "Kruangbin"}', NO_ARTICLE)

    message = state.message()["content"]
    assert "[REFLECTION 1] What went wrong: cause 1 Try instead: fix 1" in message
    assert "FAILED STEP (resource_error): search_wikipedia" in reflector[0]
    assert "lookup_artist" in reflector[0], "the reflection is told which tools exist"


def test_reflections_accumulate_and_the_third_sees_two(reflector):
    state = new()
    state.observe("search_wikipedia", '{"query": "Kruangbin"}', NO_ARTICLE)
    state.observe("search_wikipedia", '{"query": "Kruangbin band"}', NO_ARTICLE)
    state.observe("search_wikipedia", '{"query": "Kruang bin"}', NO_ARTICLE)

    assert "[REFLECTION 1]" in reflector[2] and "[REFLECTION 2]" in reflector[2]
    assert state.message()["content"].count("[REFLECTION") == 3


def test_at_most_three_reflections_per_request(reflector):
    state = new()
    for query in ("a", "b", "c", "d", "e"):
        state.observe("search_wikipedia", json.dumps({"query": query}), NO_ARTICLE)
    assert len(reflector) == reflexion.MAX_REFLECTIONS == 3


def test_the_same_failure_again_is_logged_as_ignored_not_reflected_again(reflector, monkeypatch):
    logged = []
    monkeypatch.setattr(reflexion.tracer, "log", lambda event, **fields: logged.append(event))
    state = new()
    state.observe("search_wikipedia", '{"query": "Kruangbin"}', NO_ARTICLE)
    state.observe("search_wikipedia", '{"query": "Kruangbin"}', NO_ARTICLE)     # same call, same error

    assert len(reflector) == 1
    assert "reflection_ignored" in logged


def test_repeating_a_successful_call_is_a_failure(reflector):
    # B08: get_recent_listens(100) twelve times. The second identical call already triggers a reflection.
    state = new()
    state.observe("get_summary", '{"title": "Khruangbin"}', SUMMARY)
    state.observe("get_summary", '{"title": "Khruangbin"}', SUMMARY)
    assert "FAILED STEP (repeat)" in reflector[0]


def test_unverified_songs_contradict_the_proposal(reflector):
    verified = {"success": True, "error": None, "error_category": None,
                "data": {"verified": [{"recording_mbid": "m1"}], "not_found": ["m2"]}}
    state = new()
    state.observe("verify_recordings", '{"recording_mbids": ["m1", "m2"]}', verified)
    assert "FAILED STEP (contradiction)" in reflector[0] and "m2" in reflector[0]


def test_bad_tool_arguments_are_invalid_output(reflector):
    bad = {"success": False, "data": None, "error_category": "input",
           "error": "Bad arguments for get_summary: unexpected keyword argument 'name'"}
    new().observe("get_summary", '{"name": "Khruangbin"}', bad)
    assert "FAILED STEP (invalid_output)" in reflector[0]


def test_a_declined_write_is_not_reflected_on(reflector):
    declined = {"success": False, "data": None, "error_category": "resource",
                "error": "The user declined action: create_playlist. It was NOT done. Do not retry."}
    state = new()
    state.observe("create_playlist", '{"title": "Focus"}', declined)
    assert reflector == [] and state.message() is None


def test_transient_errors_are_left_to_the_retry_loop(reflector):
    busy = {"success": False, "data": None, "error_category": "transient", "error": "HTTP 503"}
    new().observe("lookup_artist", '{"name": "GUNSHIP"}', busy)
    assert reflector == []


def test_a_failed_reflection_call_fails_open(monkeypatch):
    def broken(*args, **kwargs):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(llm, "chat", broken)
    state = new()
    state.observe("search_wikipedia", '{"query": "Kruangbin"}', NO_ARTICLE)
    assert state.message() is None


def test_a_rejected_final_answer_gets_a_reflection(agent_module, monkeypatch):
    # Trigger (c): the midterm's rejected final_answer calls (H10, B02, F03).
    calls = []

    def chat(messages, mode, tier, tools=None, tool_choice=None):
        calls.append(tools[0]["function"]["name"])
        meta = {"model": "fake", "tier": tier, "tokens_in": 1, "tokens_out": 1, "cost": 0, "latency_ms": 1}
        if tools[0]["function"]["name"] == "write_reflection":
            return reflection(1), meta
        if tier == "expensive":
            bad = {"tool_calls": [{"id": "f", "function": {"name": "final_answer", "arguments": '{"days": 3}'}}]}
            return bad, meta
        if "[REFLECTION 1]" in messages[-1]["content"]:
            good = {"status": "answered", "answer": "No new releases.", "confidence": "high"}
            return {"tool_calls": [{"id": "f", "function": {"name": "final_answer",
                                                             "arguments": json.dumps(good)}}]}, meta
        raise AssertionError("the cheap tier must be shown the reflection")

    monkeypatch.setattr(llm, "chat", chat)
    monkeypatch.setattr(agent_module, "DISABLED", {"validator"})
    status, answer = agent_module.finish([{"role": "user", "content": "Any new releases?"}], "online")
    assert (status, answer) == ("answered", "No new releases.")
    assert calls == ["final_answer", "write_reflection", "final_answer"]


def test_disable_reflexion_keeps_the_plain_retry_note(agent_module, monkeypatch):
    monkeypatch.setattr(agent_module, "DISABLED", {"reflexion"})
    note = agent_module._rejected_answer_note("TypeError: bad", "{}", [], "online")
    assert note.startswith("Your final_answer call was rejected") and "[REFLECTION" not in note
