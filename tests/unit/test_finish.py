"""Unit layer: finish(), the single exit for a normal end of a request (Part 4). No real model is called."""

import json

import llm


def tool_call(arguments: dict) -> dict:
    return {"tool_calls": [{"id": "c1", "function": {"name": "final_answer", "arguments": json.dumps(arguments)}}]}


def test_a_rejected_final_answer_is_explained_to_the_next_model(agent_module, monkeypatch):
    # traces/20261102-180823_babcf911.jsonl: both models put delete_playlist's arguments into final_answer.
    seen = []

    def chat(messages, mode, tier, tools=None, tool_choice=None):
        seen.append(messages)
        meta = {"model": "fake", "tier": tier, "tokens_in": 1, "tokens_out": 1, "cost": 0, "latency_ms": 1}
        if tier == "expensive":
            return tool_call({"playlist_mbid": "3eb68a01"}), meta
        if "rejected" in messages[-1]["content"]:
            return tool_call({"status": "answered", "answer": "I deleted nothing.", "confidence": "high"}), meta
        return tool_call({"playlist_mbid": "3eb68a01"}), meta     # without the explanation, it repeats the mistake

    monkeypatch.setattr(llm, "chat", chat)
    status, answer = agent_module.finish([{"role": "user", "content": "Delete all my playlists."}], "online")

    assert status == "answered" and answer == "I deleted nothing."
    assert "playlist_mbid" in seen[1][-1]["content"], "the cheap model must be told why the first answer was rejected"


# --- The loop, not the model, decides "stuck" (final eval: B04, B08, F03, L10, single-agent PA runs) ---

def answers_stuck(monkeypatch, agent_module):
    """A fake model whose final answer is always labeled 'stuck'. The validator is off for these tests."""
    def chat(messages, mode, tier, tools=None, tool_choice=None):
        meta = {"model": "fake", "tier": tier, "tokens_in": 1, "tokens_out": 1, "cost": 0, "latency_ms": 1}
        return tool_call({"status": "stuck", "answer": "That song doesn't exist.", "confidence": "high"}), meta
    monkeypatch.setattr(llm, "chat", chat)
    monkeypatch.setattr(agent_module, "DISABLED", {"validator"})


def test_stuck_without_a_service_failure_becomes_answered(agent_module, monkeypatch):
    answers_stuck(monkeypatch, agent_module)
    status, _ = agent_module.finish([{"role": "user", "content": "Add Purple Elephant Symphony."}], "online",
                                    service_failed=False)
    assert status == "answered"


def test_stuck_after_a_service_failure_stays_stuck(agent_module, monkeypatch):
    answers_stuck(monkeypatch, agent_module)
    status, _ = agent_module.finish([{"role": "user", "content": "Find ambient music."}], "online",
                                    service_failed=True)
    assert status == "stuck"


# --- Repeating a failed call (final eval F04: the same call 11 times) ---

def test_repeating_a_failed_call_is_not_run_again_and_stops_the_loop(agent_module, monkeypatch):
    bad = {"id": "c1", "type": "function",
           "function": {"name": "get_top_recordings_for_artist", "arguments": '{"artist_mbid": "zzyzx"}'}}
    runs = []

    def chat(messages, mode, tier, tools=None, tool_choice=None):
        meta = {"model": "fake", "tier": tier, "tokens_in": 1, "tokens_out": 1, "cost": 0, "latency_ms": 1}
        if tool_choice is not None:                   # finish() forces final_answer
            return tool_call({"status": "stuck", "answer": "No such band.", "confidence": "high"}), meta
        return {"role": "assistant", "content": "", "tool_calls": [bad]}, meta     # always the same call

    def tool(name, raw_arguments, allowed):
        runs.append(name)
        return agent_module.fail("input", "artist_mbid must be a MusicBrainz artist UUID").to_json()

    monkeypatch.setattr(agent_module.router, "route",
                        lambda request, mode: {"domains": ["catalog"], "fallback": False, "error": None, "meta": {}})
    monkeypatch.setattr(llm, "chat", chat)
    monkeypatch.setattr(agent_module, "call_tool_with_retry", tool)
    monkeypatch.setattr(agent_module, "DISABLED", {"validator", "reflexion"})

    status, answer = agent_module.run_request("Who is in Zzyzx?", [], "RULES", "GUIDANCE", "online")

    assert runs == ["get_top_recordings_for_artist"], "the identical call must run only once"
    assert status == "answered", "nothing was down, so the honest 'no such band' is answered"
    assert answer == "No such band."
