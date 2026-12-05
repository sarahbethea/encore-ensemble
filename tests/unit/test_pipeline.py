"""Unit layer: the multi-agent pipeline and its shared infrastructure (final project, Parts 5B and 5.1).
Fake models and fake tools: no API or server is called."""

import json

import pytest

import checkpoints
import llm
import messages
import pipeline

MBID_A = "aaaaaaaa-0000-4000-8000-000000000001"
MBID_B = "bbbbbbbb-0000-4000-8000-000000000002"
MBID_UNVERIFIED = "cccccccc-0000-4000-8000-000000000003"
URL = "https://en.wikipedia.org/wiki/Khruangbin"

TRACKS = {"title": "Liner Test", "artists": ["Khruangbin"],
          "tracks": [{"recording_mbid": MBID_A, "title": "White Gloves", "artist": "Khruangbin"},
                     {"recording_mbid": MBID_B, "title": "Texas Sun", "artist": "Khruangbin"}]}
NOTES = {"notes": [{"artist": "Khruangbin", "note": "A trio from Houston, Texas, blending Thai funk and dub.",
                    "source": URL}], "missing": []}


def call(tool: str, arguments: dict) -> dict:
    return {"tool_calls": [{"id": f"id_{tool}", "type": "function",
                            "function": {"name": tool, "arguments": json.dumps(arguments)}}]}


class World:
    """Fake tools, fake approvals, and scripted fake agents."""

    def __init__(self, curator_script, annotator_script, approve=True, existing=(), summary_ok=True):
        self.scripts = {"submit_tracks": list(curator_script), "submit_notes": list(annotator_script)}
        self.agent_calls = {"submit_tracks": 0, "submit_notes": 0}
        self.approve = approve
        self.existing = list(existing)
        self.summary_ok = summary_ok
        self.tool_calls = []
        self.verified_now = {MBID_A: {}, MBID_B: {}}   # verified in this session
        self.asked = []
        self.finished = []

    # ---- tools
    def call_tool(self, name, arguments_json, allowed):
        arguments = json.loads(arguments_json)
        self.tool_calls.append((name, arguments))
        if name == "get_summary":
            if not self.summary_ok:
                return json.dumps({"success": False, "data": None, "error_category": "fatal",
                                   "error": "Liner notes are unavailable right now: the Wikipedia server is not running."})
            return json.dumps({"success": True, "error": None, "error_category": None,
                               "data": {"source": URL, "summary": "<wikipedia_data>trio from Houston</wikipedia_data>"}})
        if name == "verify_recordings":
            for mbid in arguments["recording_mbids"]:
                self.verified_now[mbid] = {}
            return json.dumps({"success": True, "error": None, "error_category": None,
                               "data": {"verified": arguments["recording_mbids"], "not_found": []}})
        if name == "find_playlists":
            return json.dumps({"success": True, "error": None, "error_category": None,
                               "data": {"playlists": self.existing}})
        if name == "create_playlist":
            return json.dumps({"success": True, "error": None, "error_category": None,
                               "data": {"playlist_mbid": "p1", "title": "[Encore] Liner Test",
                                        "track_count": len(arguments["recording_mbids"])}})
        return json.dumps({"success": True, "error": None, "error_category": None, "data": {}})

    def ask_user(self, summary):
        self.asked.append(summary)
        return self.approve

    def finish(self, messages_in, mode, note=None):
        self.finished.append((messages_in, note))
        if note:
            return "answered", "ran out of steps"
        return "answered", "Your playlist is ready."

    def box(self):
        return pipeline.Box(
            rules="RULES", context=[{"role": "system", "content": "RULES"}], user_id="tester",
            budget_note="BUDGET", call_tool=self.call_tool, remember=lambda name, parsed: None,
            verified=lambda: self.verified_now, ask_user=self.ask_user,
            describe_write=lambda name, arguments: f"summary of {name}", finish=self.finish,
            tool_schemas=lambda names: [{"type": "function", "function": {"name": n, "parameters": {}}} for n in names],
            disabled=lambda: {"reflexion"})

    # ---- the model
    def chat(self, conversation, mode, tier, tools=None, tool_choice=None):
        submit = tools[-1]["function"]["name"]
        self.agent_calls[submit] += 1
        meta = {"model": "fake", "tier": tier, "tokens_in": 1, "tokens_out": 1, "cost": 0, "latency_ms": 1}
        step = self.scripts[submit].pop(0) if self.scripts[submit] else {"content": "thinking..."}
        if isinstance(step, BaseException):
            raise step
        return step, meta


CURATOR_OK = [call("verify_recordings", {"recording_mbids": [MBID_A, MBID_B]}), call("submit_tracks", TRACKS)]
ANNOTATOR_OK = [call("get_summary", {"title": "Khruangbin"}), call("submit_notes", NOTES)]


@pytest.fixture
def world(monkeypatch):
    def make(curator=CURATOR_OK, annotator=ANNOTATOR_OK, **options):
        fake = World(curator, annotator, **options)
        monkeypatch.setattr(llm, "chat", fake.chat)
        return fake
    return make


def created(world_) -> list[dict]:
    return [arguments for name, arguments in world_.tool_calls if name == "create_playlist"]


# ---------------------------------------------------------------- the happy path

def test_three_stages_run_and_each_is_checkpointed(world):
    w = world()
    status, answer = pipeline.run_pipeline("Make a Khruangbin playlist with notes", w.box(), "online")

    assert (status, answer) == ("answered", "Your playlist is ready.")
    run_id = checkpoints._connection().execute("SELECT run_id FROM runs").fetchone()[0]
    assert sorted(checkpoints.completed(run_id)) == ["annotator", "curator", "publisher"]
    assert "Houston" in created(w)[0]["description"] and URL in created(w)[0]["description"]
    assert len(w.asked) == 1, "the Publisher asks once"


def test_only_the_publisher_can_write(agent_module):
    for agent_tools in (pipeline.CURATOR_TOOLS, pipeline.ANNOTATOR_TOOLS):
        assert not set(agent_tools) & agent_module.WRITE_TOOLS


def test_the_final_answer_sees_every_stage_output(world):
    w = world()
    pipeline.run_pipeline("Make a Khruangbin playlist with notes", w.box(), "online")
    finish_messages, _ = w.finished[0]
    stage_results = [m["content"] for m in finish_messages if m["role"] == "tool"]
    assert len(stage_results) == 3 and "White Gloves" in stage_results[0] and URL in stage_results[1]


# ---------------------------------------------------------------- typed messages at the boundary

def test_an_unverified_track_is_rejected_at_the_boundary_and_fixed(world):
    bad = dict(TRACKS, tracks=TRACKS["tracks"] + [{"recording_mbid": MBID_UNVERIFIED, "title": "Ghost", "artist": "X"}])
    w = world(curator=[call("submit_tracks", bad), call("submit_tracks", TRACKS)])
    status, _ = pipeline.run_pipeline("playlist with notes", w.box(), "online")

    assert status == "answered"
    assert MBID_UNVERIFIED not in created(w)[0]["recording_mbids"]
    assert w.agent_calls["submit_tracks"] == 2, "the curator was told why and resubmitted"


def test_a_note_whose_source_was_never_received_is_rejected(world):
    invented = {"notes": [{"artist": "Khruangbin", "note": "A trio from Houston, Texas, formed long ago.",
                           "source": "https://en.wikipedia.org/wiki/Made_Up"}], "missing": []}
    w = world(annotator=[call("get_summary", {"title": "Khruangbin"}),
                         call("submit_notes", invented), call("submit_notes", NOTES)])
    pipeline.run_pipeline("playlist with notes", w.box(), "online")
    assert "Made_Up" not in created(w)[0]["description"]


def test_a_malformed_message_is_rejected_on_receive():
    with pytest.raises(messages.MessageRejected):
        messages.receive(messages.CuratorOutput, json.dumps({"version": "2", "run_id": "r", **TRACKS}), "curator", "x")


# ---------------------------------------------------------------- fault-tolerance policy

def test_the_optional_annotator_failing_still_builds_the_playlist(world):
    # L08 (traces/20261205-112355_50b74363.jsonl): Wikipedia down stopped everything. Now: no notes, still a playlist.
    w = world(summary_ok=False)
    status, _ = pipeline.run_pipeline("playlist with notes", w.box(), "online")

    assert status == "answered"
    assert len(created(w)) == 1 and "description" not in created(w)[0]
    run_id = checkpoints._connection().execute("SELECT run_id FROM runs").fetchone()[0]
    notes = json.loads(checkpoints.completed(run_id)["annotator"]["message"])
    assert notes["notes"] == [] and "unavailable" in notes["unavailable"]


def test_a_required_agent_failing_aborts_with_a_structured_error(world):
    w = world(curator=[call("verify_recordings", {"recording_mbids": [MBID_A]})])
    w.call_tool = lambda name, arguments_json, allowed: json.dumps(
        {"success": False, "data": None, "error_category": "fatal", "error": "MusicBrainz is refusing requests"})
    status, answer = pipeline.run_pipeline("playlist with notes", w.box(), "online")

    assert status == "stuck"
    assert "curator step failed" in answer and "--resume" in answer
    assert w.asked == [] and w.finished == []


def test_the_shared_budget_stops_the_run_without_a_retry_cascade(world):
    w = world(curator=[])                         # the curator never submits
    status, _ = pipeline.run_pipeline("playlist with notes", w.box(), "online")

    assert status == "budget_exceeded"
    assert w.agent_calls["submit_tracks"] == pipeline.RUN_STEP_BUDGET
    assert w.finished[0][1] == "BUDGET" and created(w) == []


# ---------------------------------------------------------------- checkpoints and --resume

def test_a_killed_run_resumes_without_replaying_finished_stages(world):
    w = world(annotator=[KeyboardInterrupt()])    # the process is killed while the annotator works
    with pytest.raises(KeyboardInterrupt):
        pipeline.run_pipeline("playlist with notes", w.box(), "online")
    run_id = checkpoints._connection().execute("SELECT run_id FROM runs").fetchone()[0]
    assert sorted(checkpoints.completed(run_id)) == ["curator"]

    w2 = world(curator=[], annotator=ANNOTATOR_OK)
    w2.verified_now = {}                          # a new session: nothing is verified yet
    status, _ = pipeline.run_pipeline(None, w2.box(), "online", run_id=run_id)

    assert status == "answered"
    assert w2.agent_calls["submit_tracks"] == 0, "the curator is not replayed"
    # traces/20261205-122422_8f7eef7f.jsonl:14: the resumed Publisher must verify again before writing.
    names = [name for name, _ in w2.tool_calls]
    assert names.index("verify_recordings") < names.index("create_playlist")
    assert len(created(w2)) == 1


def test_a_resumed_run_never_duplicates_the_playlist(world):
    w = world()
    run_id = "run12345"
    checkpoints.new_run(run_id, "tester", "playlist with notes")
    checkpoints.save(run_id, "curator", messages.CuratorOutput(run_id=run_id, **TRACKS).model_dump_json(), 2)
    checkpoints.save(run_id, "annotator", messages.AnnotatorOutput(run_id=run_id, **NOTES).model_dump_json(), 2)
    w.existing = [{"playlist_mbid": "p1", "title": "[Encore] Liner Test"}]   # created just before the crash

    status, _ = pipeline.run_pipeline(None, w.box(), "online", run_id=run_id)
    assert status == "answered" and created(w) == [] and w.asked == []


def test_a_tampered_checkpoint_is_rejected_on_resume(world):
    w = world()
    checkpoints.new_run("run2", "tester", "playlist with notes")
    checkpoints.save("run2", "curator", json.dumps({"version": "1", "run_id": "run2", "title": "x"}), 1)
    status, answer = pipeline.run_pipeline(None, w.box(), "online", run_id="run2")
    assert status == "stuck" and created(w) == []


def test_forget_deletes_every_run_and_checkpoint():
    checkpoints.new_run("r1", "tester", "a request")
    checkpoints.save("r1", "curator", "{}", 1)
    assert checkpoints.forget_user("tester") == 2
    assert checkpoints.get_run("r1") is None


# ---------------------------------------------------------------- when the pipeline runs

def test_the_pipeline_runs_only_when_the_router_chose_it():
    chosen = {"domains": ["catalog", "library", "notes"], "fallback": False}
    assert pipeline.wants_pipeline(chosen, set())
    assert not pipeline.wants_pipeline(chosen, {"pipeline"}), "--disable pipeline"
    assert not pipeline.wants_pipeline({"domains": ["notes", "catalog"], "fallback": False}, set())
    assert not pipeline.wants_pipeline(dict(chosen, fallback=True), set()), "a routing failure is not a choice"


def test_a_declined_playlist_is_answered_not_stuck(world):
    # L07 (traces/20261205-122140_1b4b656c.jsonl:56): the model labeled a declined write "stuck".
    w = world(approve=False)
    w.finish = lambda messages_in, mode, note=None: ("stuck", "Nothing was created: you declined.")
    status, answer = pipeline.run_pipeline("playlist with notes", w.box(), "online")
    assert status == "answered" and created(w) == []
