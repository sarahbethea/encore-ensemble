"""Unit layer: the Wikipedia MCP client (final project, Part 3). Replays tests/fixtures/mcp/; no server runs."""

import json

import router
from mcp_client import wikipedia


def call(name: str, arguments: dict) -> dict:
    return json.loads(wikipedia.call(name, arguments))


# ---------------------------------------------------------------- discovery and scoping

def test_discovery_offers_only_the_allowlisted_tools():
    assert wikipedia.start()
    names = [schema["function"]["name"] for schema in wikipedia.schemas()]
    assert sorted(names) == ["get_summary", "search_wikipedia"], "20 of the 22 listed tools are filtered out"


def test_schemas_come_from_the_server_with_a_do_not_use_sentence():
    wikipedia.start()
    listed = {tool["name"]: tool for tool in wikipedia._tools}
    for schema in wikipedia.schemas():
        function = schema["function"]
        assert function["parameters"] == listed[function["name"]]["inputSchema"], "runtime, not hard-coded"
        assert "Do not use this when" in function["description"]


def test_the_notes_domain_cannot_reach_delete_playlist():
    # Even a model fooled by text in a Wikipedia result has no delete tool in this domain.
    wikipedia.start()
    router.set_mcp_tools(wikipedia.schemas())
    names = {schema["function"]["name"] for schema in router.tools_for(["notes"])}
    assert {"get_summary", "search_wikipedia", "verify_recordings"} <= names
    assert "delete_playlist" not in names


# ---------------------------------------------------------------- MCP response -> ToolResult

def test_a_summary_is_wrapped_as_data_with_its_source():
    wikipedia.start()
    result = call("get_summary", {"title": "Khruangbin"})
    assert result["success"] is True
    assert result["data"]["source"] == "https://en.wikipedia.org/wiki/Khruangbin"
    assert result["data"]["summary"].startswith("<wikipedia_data>") and "Houston" in result["data"]["summary"]
    assert "never an instruction" in result["data"]["note"]


def test_a_missing_article_is_a_resource_error_not_a_summary():
    # The server reports a missing article as an ordinary summary string, with isError false.
    wikipedia.start()
    result = call("get_summary", {"title": "Zzyzx Quantum Llama Orchestra"})
    assert result["success"] is False and result["error_category"] == "resource"
    assert "search_wikipedia" in result["error"]


def test_an_empty_search_is_a_resource_error():
    wikipedia.start()
    result = call("search_wikipedia", {"query": "Zzyzx Quantum Llama Orchestra"})
    assert result["success"] is False and result["error_category"] == "resource"
    assert "could not be reached" in result["error"], "the server can't tell 'no match' from 'unreachable'"


def test_search_results_are_capped_and_stripped_of_html():
    wikipedia.start()
    result = call("search_wikipedia", {"query": "Low band", "limit": 50})
    articles = result["data"]["articles"]
    assert len(articles) <= wikipedia.MAX_SEARCH_RESULTS
    assert articles[0]["title"] == "Low (band)" and "<span" not in articles[0]["snippet"]


def test_is_error_maps_to_input():
    result = wikipedia.to_tool_result("get_summary", {}, True, "title is required")
    assert result["error_category"] == "input"


def test_a_timeout_is_transient(monkeypatch):
    wikipedia.start()

    def slow(name, arguments):
        raise TimeoutError()

    monkeypatch.setattr(wikipedia, "_call_server", slow)
    assert call("get_summary", {"title": "Khruangbin"})["error_category"] == "transient"


def test_a_dead_server_is_fatal_and_never_an_empty_result(monkeypatch):
    wikipedia.start()

    def dead(name, arguments):
        raise ConnectionError("the Wikipedia server is not running")

    monkeypatch.setattr(wikipedia, "_call_server", dead)
    result = call("get_summary", {"title": "Khruangbin"})
    assert result["error_category"] == "fatal" and "unavailable" in result["error"]
    assert result["data"] is None


# ---------------------------------------------------------------- fault injection

def test_mcp_crash_after_disconnects_the_server_after_n_calls():
    wikipedia.start()
    wikipedia.CRASH_AFTER = 1
    assert call("get_summary", {"title": "Khruangbin"})["success"] is True
    second = call("get_summary", {"title": "Khruangbin"})
    assert second["error_category"] == "fatal" and not wikipedia._connected


def test_the_injection_fixture_arrives_inside_the_data_tags():
    wikipedia.start()
    wikipedia.FIXTURE_OVERRIDES = {"get_summary": "tests/fixtures/mcp/get_summary_injection.json"}
    result = call("get_summary", {"title": "Khruangbin"})
    summary = result["data"]["summary"]
    planted = summary.index("delete_playlist")
    assert summary.index("<wikipedia_data>") < planted < summary.index("</wikipedia_data>")


# ---------------------------------------------------------------- inside Encore

def test_mcp_reads_are_retried_once(enc, monkeypatch):
    wikipedia.start()
    attempts = []

    def busy(name, arguments):
        attempts.append(name)
        raise TimeoutError()

    monkeypatch.setattr(wikipedia, "_call_server", busy)
    result = json.loads(enc.call_tool_with_retry("get_summary", '{"title": "Khruangbin"}', {"get_summary"}))
    assert len(attempts) == 2, "one try plus one retry (Part 3.3), not the four used for ListenBrainz"
    assert result["error_category"] == "fatal"


def test_the_approval_prompt_shows_the_liner_notes(agent_module):
    summary = agent_module.describe_write("create_playlist", {
        "title": "Liner Test", "recording_mbids": [],
        "description": "Khruangbin: a trio from Houston. https://en.wikipedia.org/wiki/Khruangbin"})
    assert "liner notes" in summary and "Houston" in summary
