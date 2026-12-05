"""Unit layer: working-memory compression (Part 5.1). No real model is called."""

import json

import requests

import llm
import working_memory

# Recording MBIDs, so selective retention has IDs to look for.
MBID_A = "aaaaaaaa-0000-4000-8000-000000000001"
MBID_B = "bbbbbbbb-0000-4000-8000-000000000002"


def step(call_id: str, tool: str, arguments: dict, result_data: dict, padding: int = 9000) -> list[dict]:
    """One loop step: the assistant's tool call, then a large tool result (about padding/4 tokens)."""
    call = {"id": call_id, "type": "function", "function": {"name": tool, "arguments": json.dumps(arguments)}}
    result = {"success": True, "data": result_data, "padding": "x" * padding}
    return [{"role": "assistant", "content": "", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": call_id, "content": json.dumps(result)}]


def b08_history() -> list[dict]:
    """Like B08: the same large listens result, three times in one request."""
    history = [{"role": "user", "content": "Show me my last 500 listens."}]
    for number in (1, 2, 3):
        history += step(f"c{number}", "get_recent_listens", {"count": 100}, {"listens": [MBID_A]})
    return history


def fake_summarizer(monkeypatch, summary="The user asked for 500 listens; Encore fetched 100 three times."):
    """Replace the cheap model. Returns the list of texts it was asked to summarize."""
    seen = []

    def chat(messages, mode, tier, tools=None, tool_choice=None):
        seen.append(messages[-1]["content"])
        meta = {"model": "fake", "tier": tier, "tokens_in": 1, "tokens_out": 1, "cost": 0, "latency_ms": 1}
        return {"content": summary}, meta

    monkeypatch.setattr(llm, "chat", chat)
    return seen


def test_a_short_conversation_is_left_alone(monkeypatch):
    seen = fake_summarizer(monkeypatch)
    history = [{"role": "user", "content": "Who is in Khruangbin?"}]
    history += step("c1", "lookup_artist", {"name": "Khruangbin"}, {"name": "Khruangbin"}, padding=100)

    assert working_memory.compress_if_needed(history, "online", "tester") is None
    assert len(history) == 3 and seen == [], "under the threshold, nothing changes and no model is called"


def test_a_long_request_is_compressed_to_the_request_and_its_newest_step(monkeypatch):
    fake_summarizer(monkeypatch)
    history = b08_history()
    newest_step = history[-2:]

    outcome = working_memory.compress_if_needed(history, "online", "tester")

    assert outcome["action"] == "compressed" and outcome["summarizer"] == "model"
    assert outcome["tokens_after"] < working_memory.HISTORY_TOKEN_BUDGET * working_memory.COMPRESS_AT
    assert history[0]["role"] == "system" and "fetched 100 three times" in history[0]["content"]
    assert history[1] == {"role": "user", "content": "Show me my last 500 listens."}
    assert history[2:] == newest_step, "the newest step is kept word for word"


def test_every_kept_tool_result_still_follows_its_call(monkeypatch):
    # The API rejects a tool result whose tool call was compressed away, so cuts happen between steps.
    fake_summarizer(monkeypatch)
    history = b08_history()
    working_memory.compress_if_needed(history, "online", "tester")

    call_ids = set()
    for message in history:
        if message["role"] == "assistant":
            for call in message.get("tool_calls") or []:
                call_ids.add(call["id"])
        if message["role"] == "tool":
            assert message["tool_call_id"] in call_ids


def test_the_raw_messages_are_archived_and_forget_deletes_them(monkeypatch):
    fake_summarizer(monkeypatch)
    history = b08_history()
    outcome = working_memory.compress_if_needed(history, "online", "tester")

    archive = working_memory.ARCHIVE_DIR / "tester" / outcome["archive"]
    archived = [json.loads(line)["message"] for line in archive.read_text().splitlines()]
    assert len(archived) == outcome["messages_compressed"] == 4      # two steps: 2 calls + 2 results
    assert archived[0]["tool_calls"][0]["id"] == "c1"

    assert working_memory.forget_user("tester") == 4
    assert not (working_memory.ARCHIVE_DIR / "tester").exists()


def test_a_failed_summarizer_still_compresses_with_a_plain_summary(monkeypatch):
    def broken_chat(*args, **kwargs):
        raise requests.ConnectionError("model unreachable")

    monkeypatch.setattr(llm, "chat", broken_chat)
    history = b08_history()
    outcome = working_memory.compress_if_needed(history, "online", "tester")

    assert outcome["summarizer"] == "mechanical"
    assert "get_recent_listens" in history[0]["content"], "the plain summary still says what was called"
    assert outcome["tokens_after"] < outcome["tokens_before"]


def test_old_results_no_later_step_used_are_dropped_before_summarizing(monkeypatch):
    seen = fake_summarizer(monkeypatch)
    history = [{"role": "user", "content": "Make a playlist from my loved songs."}]
    history += step("c1", "get_recent_listens", {"count": 100}, {"listens": [MBID_A]})   # never used
    history += step("c2", "get_feedback", {"kind": "loved"}, {"recordings": [MBID_B]})   # used below
    history += step("c3", "verify_recordings", {"recording_mbids": [MBID_B]}, {"verified": [MBID_B]})

    outcome = working_memory.compress_if_needed(history, "online", "tester")

    assert outcome["tool_results_dropped"] == 1
    assert "get_recent_listens: dropped, no later step used it" in seen[0]
    assert MBID_A not in seen[0] and MBID_B in seen[0]


def test_the_active_playlist_survives_compression(agent_module, monkeypatch):
    # Workbook B: "working memory compressed without losing the active playlist". The playlist lives
    # in hot state, which build_messages adds to every call, so compressing history can't remove it.
    fake_summarizer(monkeypatch)
    agent_module.remember_from_result("create_playlist", {"success": True, "data": {
        "playlist_mbid": "p1", "title": "[Encore] Focus", "track_count": 5}})
    history = b08_history()

    working_memory.compress_if_needed(history, "online", agent_module.ENCORE_USER_ID)
    messages = agent_module.build_messages("RULES", "GUIDANCE", "add it to that playlist", history)

    state_block = messages[3]["content"]
    assert "[Encore] Focus" in state_block and "p1" in state_block
