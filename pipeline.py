"""
Multi-agent pipeline (final project, Part 5B), for "make me a playlist with liner notes":

    orchestrator (code) ──▶ CuratorAgent ──▶ AnnotatorAgent ──▶ Publisher ──▶ final_answer + validator
                            REQUIRED          OPTIONAL            REQUIRED
                            read tools        Wikipedia (MCP)     the only approval owner

Justification (Part 5): context overflow and specialization. In the single loop one context did
everything: L04 used all 12 steps and 6.4k tokens and never wrote a note, and one failing half stopped
the other (L02, L08). Here each agent has a short prompt, only its own tools, and a small context.

Shared infrastructure (Part 5.1):
  - typed messages:  messages.py, validated on send and receive, rejected at the boundary
  - fault tolerance: REQUIRED / OPTIONAL below. A required agent failing aborts with a structured error;
                     the optional annotator failing gives a playlist without notes, plus a logged error
  - checkpoints:     checkpoints.py; --resume <run_id> starts at the first unfinished stage
  - run budget:      RUN_STEP_BUDGET model steps for the whole run, shared by every agent
  - topology:        a DAG; messages go orchestrator -> agent -> orchestrator, never agent to agent.
                     Only the Publisher asks for approval; only run_session writes episodic memory.

Encore's helpers arrive in `box` (built by encore.py), so this module never imports encore.py.
"""

import dataclasses
import json
import uuid
from pathlib import Path
from typing import Callable

import requests

import checkpoints
import llm
import messages
import reflexion
import tracer
from messages import (AnnotatorInput, AnnotatorOutput, AnnotatorSubmission, CuratorInput, CuratorOutput,
                      CuratorSubmission, MessageRejected, PublisherInput, PublisherOutput)

PROMPT_DIR = Path(__file__).parent / "prompts" / "agents"
STAGES = ("curator", "annotator", "publisher")
REQUIRED = {"curator", "publisher"}         # failure aborts the run with a structured error
OPTIONAL = {"annotator"}                    # failure gives a partial result plus a logged error
RUN_STEP_BUDGET = 24                        # model steps for the whole run, all agents together

CURATOR_TOOLS = ["get_recent_listens", "get_feedback", "lookup_artist", "get_top_recordings_for_artist",
                 "search_recordings", "verify_recordings", "lb_radio"]
ANNOTATOR_TOOLS = ["search_wikipedia", "get_summary"]
ENCORE_MARKER = "[Encore]"


@dataclasses.dataclass(frozen=True)
class Box:
    """Everything the pipeline needs from Encore, passed in by encore.py (so tests can pass fakes)."""
    rules: str                              # the reinjected Rules section, first in every agent's context
    context: list                           # rules + guidance (+ memories) for the final answer
    user_id: str
    budget_note: str
    call_tool: Callable                     # (name, arguments_json, allowed) -> ToolResult JSON, with retries
    remember: Callable                      # (name, parsed result) -> None: hot state
    verified: Callable                      # () -> {mbid: recording} verified this session
    ask_user: Callable                      # (summary) -> bool: the approval prompt
    describe_write: Callable                # (name, arguments) -> summary text
    finish: Callable                        # (messages, mode, note) -> (status, answer): final_answer + validator
    tool_schemas: Callable                  # (names) -> schemas, including MCP ones discovered this session
    disabled: Callable                      # () -> the set of disabled patterns

    def with_call_tool(self, call_tool: Callable) -> "Box":
        return dataclasses.replace(self, call_tool=call_tool)


class BudgetExceeded(Exception):
    """The run's shared step budget is used up."""


class AgentFailed(Exception):
    """An agent could not produce its output (a fatal tool error, or it never submitted)."""


class RunBudget:
    """One step budget shared by every agent in the run (resumed runs keep counting from where they were)."""

    def __init__(self, total: int, used: int = 0):
        self.total = total
        self.used = used

    def take(self, agent: str) -> None:
        if self.used >= self.total:
            raise BudgetExceeded(f"the run used all {self.total} model steps (last agent: {agent})")
        self.used += 1


def wants_pipeline(route: dict, disabled: set) -> bool:
    """The pipeline handles 'a playlist with liner notes': the router CHOSE both notes and library.
    A routing failure falls back to every domain, which includes both; that must not start a pipeline."""
    if "pipeline" in disabled or route["fallback"]:
        return False
    return "notes" in route["domains"] and "library" in route["domains"]


# ---------------------------------------------------------------- one agent: choose, act, observe

def run_agent(name: str, task: str, tool_names: list[str], submit_name: str, submit_model: type,
              box, budget: RunBudget, mode: str, boundary_check=None):
    """A bounded ReAct loop for one agent. Returns its validated submission.

    The agent sees only its own prompt, its own tools, and the task. It finishes by calling its
    submit tool; that submission is validated (Pydantic + boundary_check) and, if rejected, the agent
    is told why and may fix it, within the shared budget.
    """
    prompt = (PROMPT_DIR / f"{name}_v1.md").read_text(encoding="utf-8")
    schemas = box.tool_schemas(tool_names) + [
        messages.submission_schema(submit_model, submit_name, f"Hand in your result. This ends your turn.")]
    allowed = set(tool_names)
    conversation = [{"role": "system", "content": box.rules},
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": task}]
    reflections = reflexion.Reflections(task, allowed, mode)

    while True:
        budget.take(name)
        outgoing = list(conversation)
        if "reflexion" not in box.disabled() and reflections.message():
            outgoing.append(reflections.message())
        message, meta = llm.chat(outgoing, mode, "cheap", schemas)
        tool_calls = message.get("tool_calls") or []
        tracer.log("llm_call", purpose="agent_step", tools_requested=[c["function"]["name"] for c in tool_calls],
                   **meta)

        if not tool_calls:
            conversation.append({"role": "assistant", "content": message.get("content") or ""})
            conversation.append({"role": "system", "content": f"Call {submit_name} to hand in your result."})
            continue

        conversation.append({"role": "assistant", "content": message.get("content") or "", "tool_calls": tool_calls})
        for call in tool_calls:
            tool = call["function"]["name"]
            raw_arguments = call["function"]["arguments"] or "{}"

            if tool == submit_name:
                try:
                    submission = submit_model.model_validate_json(raw_arguments)
                    if boundary_check is not None:
                        boundary_check(submission)
                    return submission
                except (ValueError, json.JSONDecodeError) as exc:       # pydantic's ValidationError is a ValueError
                    problem = str(exc).splitlines()[0][:300] if str(exc) else type(exc).__name__
                    tracer.log("agent_msg", direction="send", sender=name, receiver="orchestrator",
                               message_type=submit_model.__name__, valid=False,
                               message=f"rejected at the boundary: {problem}")
                    result = json.dumps({"success": False, "data": None, "error_category": "input",
                                         "error": f"Rejected at the boundary: {problem}. Fix it and submit again."})
            else:
                result = box.call_tool(tool, raw_arguments, allowed)
                parsed = json.loads(result)
                box.remember(tool, parsed)
                if "reflexion" not in box.disabled():
                    reflections.observe(tool, raw_arguments, parsed)
                if parsed.get("error_category") == "fatal":
                    raise AgentFailed(parsed.get("error") or f"{tool} failed")
            conversation.append({"role": "tool", "tool_call_id": call["id"], "content": result})


# ---------------------------------------------------------------- the stages

def curate(run_id: str, request: str, box, budget: RunBudget, mode: str) -> CuratorOutput:
    task_message = messages.send(CuratorInput(run_id=run_id, request=request), "orchestrator", "curator")

    def every_track_is_verified(submission: CuratorSubmission) -> None:
        verified = box.verified()
        unverified = [track.recording_mbid for track in submission.tracks if track.recording_mbid not in verified]
        if unverified:
            raise ValueError(f"not verified this session: {unverified}; call verify_recordings first")

    submission = run_agent("curator", f"Request: {request}\n(message: {task_message})", CURATOR_TOOLS,
                           "submit_tracks", CuratorSubmission, box, budget, mode, every_track_is_verified)
    return CuratorOutput(run_id=run_id, **submission.model_dump())


def annotate(run_id: str, request: str, curated: CuratorOutput, box, budget: RunBudget, mode: str) -> AnnotatorOutput:
    task_message = messages.send(AnnotatorInput(run_id=run_id, request=request, artists=curated.artists),
                                 "orchestrator", "annotator")
    sources_seen = set()
    original_call_tool = box.call_tool

    def call_and_collect(tool, raw_arguments, allowed):
        # Remember every source URL a get_summary result really contained.
        result = original_call_tool(tool, raw_arguments, allowed)
        parsed = json.loads(result)
        if tool == "get_summary" and parsed.get("success"):
            sources_seen.add(parsed["data"]["source"])
        return result

    def every_source_was_received(submission: AnnotatorSubmission) -> None:
        unknown = [note.source for note in submission.notes if note.source not in sources_seen]
        if unknown:
            raise ValueError(f"these sources did not come from a get_summary result: {unknown}")

    box_for_annotator = box.with_call_tool(call_and_collect)
    task = f"Artists: {', '.join(curated.artists)}\n(message: {task_message})"
    submission = run_agent("annotator", task, ANNOTATOR_TOOLS, "submit_notes", AnnotatorSubmission,
                           box_for_annotator, budget, mode, every_source_was_received)
    return AnnotatorOutput(run_id=run_id, **submission.model_dump())


def publish(run_id: str, curated: CuratorOutput, notes: AnnotatorOutput, box) -> PublisherOutput:
    """The only stage that writes, and the only approval owner. Code, not a model: it gets typed input."""
    inbound = PublisherInput(run_id=run_id, title=curated.title, tracks=curated.tracks, notes=notes.notes)
    messages.receive(PublisherInput, messages.send(inbound, "orchestrator", "publisher"), "orchestrator", "publisher")

    description = "\n".join(f"{note.artist}: {note.note} ({note.source})" for note in inbound.notes)
    title = inbound.title.strip()
    if not title.startswith(ENCORE_MARKER):
        title = f"{ENCORE_MARKER} {title}"

    # A resumed run must never duplicate a playlist it created before the checkpoint was saved.
    found = json.loads(box.call_tool("find_playlists", json.dumps({"query": inbound.title}), {"find_playlists"}))
    if found.get("success"):
        for playlist in found["data"]["playlists"]:
            if playlist["title"] == title:
                return PublisherOutput(run_id=run_id, title=title, playlist_mbid=playlist["playlist_mbid"],
                                       track_count=len(inbound.tracks), created=False, existing=True,
                                       description=description)

    # Verify-before-write holds per SESSION. A resumed run is a new session, so the Curator's checks from
    # the interrupted one don't count (traces/20261205-122422_8f7eef7f.jsonl:14): verify again, and drop
    # any track that no longer verifies, rather than trust a checkpoint that may be days old.
    mbids = [track.recording_mbid for track in inbound.tracks]
    unverified = [mbid for mbid in mbids if mbid not in box.verified()]
    if unverified:
        checked = json.loads(box.call_tool("verify_recordings", json.dumps({"recording_mbids": unverified}),
                                           {"verify_recordings"}))
        box.remember("verify_recordings", checked)
        if not checked.get("success") and checked.get("error_category") != "resource":
            raise AgentFailed(f"could not re-verify the tracks: {checked.get('error')}")
        tracer.log("checkpoint", stage="publisher", action="reverified", checked=len(unverified),
                   message="tracks from the checkpoint were verified again in this session")
        mbids = [mbid for mbid in mbids if mbid in box.verified()]
        if not mbids:
            raise AgentFailed("none of the curated tracks could be verified in this session")

    arguments = {"title": inbound.title, "recording_mbids": mbids}
    if description:
        arguments["description"] = description
    summary = box.describe_write("create_playlist", arguments)
    if not box.ask_user(summary):
        tracer.log("approval", tool="create_playlist", args=arguments, decision="declined", summary=summary)
        return PublisherOutput(run_id=run_id, title=title, track_count=len(inbound.tracks), created=False,
                               declined=True, description=description)
    tracer.log("approval", tool="create_playlist", args=arguments, decision="approved", summary=summary)

    result = json.loads(box.call_tool("create_playlist", json.dumps(arguments), {"create_playlist"}))
    box.remember("create_playlist", result)
    if not result.get("success"):
        raise AgentFailed(f"create_playlist failed: {result.get('error')}")
    return PublisherOutput(run_id=run_id, title=result["data"]["title"], playlist_mbid=result["data"]["playlist_mbid"],
                           track_count=result["data"]["track_count"], created=True, description=description)


# ---------------------------------------------------------------- the orchestrator

def _load(stage: str, model: type, saved: dict):
    """A finished stage's output from its checkpoint, validated again on the way in."""
    tracer.log("checkpoint", stage=stage, action="loaded", message="finished before; not replayed")
    return messages.receive(model, saved["message"], stage, "orchestrator")


def _save(run_id: str, stage: str, output, budget: RunBudget, steps_before: int):
    text = messages.send(output, stage, "orchestrator")
    checkpoints.save(run_id, stage, text, budget.used - steps_before)
    tracer.log("checkpoint", stage=stage, action="saved", steps_used=budget.used - steps_before)
    return messages.receive(type(output), text, stage, "orchestrator")


def _evidence_messages(request: str, outputs: dict) -> list[dict]:
    """The stage outputs as tool results, so finish() and the validator see what each stage produced."""
    calls = []
    results = []
    for stage, output in outputs.items():
        calls.append({"id": f"stage_{stage}", "type": "function",
                      "function": {"name": f"{stage}_agent", "arguments": "{}"}})
        results.append({"role": "tool", "tool_call_id": f"stage_{stage}",
                        "content": json.dumps({"success": True, "data": output.model_dump()})})
    return [{"role": "user", "content": request},
            {"role": "assistant", "content": "", "tool_calls": calls}] + results


def run_pipeline(request: str | None, box, mode: str, run_id: str | None = None) -> tuple[str, str]:
    """Run (or resume) one pipeline request. Returns (status, answer)."""
    if run_id is None:
        run_id = uuid.uuid4().hex[:8]
        checkpoints.new_run(run_id, box.user_id, request)
        print(f"  (pipeline run {run_id}; if it is interrupted: python encore.py online --resume {run_id})")
        done = {}
    else:
        run = checkpoints.get_run(run_id)
        if run is None:
            return "stuck", f"There is no pipeline run '{run_id}' to resume."
        request = run["request"]
        done = checkpoints.completed(run_id)
        tracer.set_context(run_id=run_id, agent="orchestrator")
        tracer.log("resume", completed_stages=sorted(done), request=request)

    tracer.set_context(run_id=run_id, agent="orchestrator")
    tracer.log("pipeline_start", stages=list(STAGES), required=sorted(REQUIRED), optional=sorted(OPTIONAL),
               budget=RUN_STEP_BUDGET)
    budget = RunBudget(RUN_STEP_BUDGET, used=sum(stage["steps_used"] for stage in done.values()))
    outputs = {}
    note = None
    status = None
    answer = None

    try:
        # Stage 1: Curator (required)
        if "curator" in done:
            outputs["curator"] = _load("curator", CuratorOutput, done["curator"])
        else:
            tracer.set_context(agent="curator")
            before = budget.used
            outputs["curator"] = _save(run_id, "curator", curate(run_id, request, box, budget, mode), budget, before)

        # Stage 2: Annotator (optional): its failure means no notes, not no playlist.
        if "annotator" in done:
            outputs["annotator"] = _load("annotator", AnnotatorOutput, done["annotator"])
        else:
            tracer.set_context(agent="annotator")
            before = budget.used
            try:
                annotated = annotate(run_id, request, outputs["curator"], box, budget, mode)
            except (AgentFailed, MessageRejected, requests.RequestException) as exc:
                tracer.log("agent_error", required=False, message=f"{type(exc).__name__}: {exc}"[:300],
                           policy="optional: continue without liner notes")
                annotated = AnnotatorOutput(run_id=run_id, notes=[], missing=outputs["curator"].artists,
                                            unavailable=f"liner notes unavailable: {exc}"[:300])
            outputs["annotator"] = _save(run_id, "annotator", annotated, budget, before)

        # Stage 3: Publisher (required; the only approval owner)
        if "publisher" in done:
            outputs["publisher"] = _load("publisher", PublisherOutput, done["publisher"])
        else:
            tracer.set_context(agent="publisher")
            before = budget.used
            outputs["publisher"] = _save(run_id, "publisher",
                                         publish(run_id, outputs["curator"], outputs["annotator"], box), budget, before)

    except BudgetExceeded as exc:
        tracer.set_context(agent="orchestrator")
        tracer.log("agent_error", required=True, message=str(exc), policy="run budget exhausted: stop, no retries")
        note = box.budget_note
    except (AgentFailed, MessageRejected, requests.RequestException) as exc:
        tracer.set_context(agent="orchestrator")
        failed = next((stage for stage in STAGES if stage not in outputs), "pipeline")
        tracer.log("agent_error", required=True, stage=failed, message=f"{type(exc).__name__}: {exc}"[:300],
                   policy="required agent failed: abort with a structured error")
        status = "stuck"
        answer = (f"I couldn't finish your playlist: the {failed} step failed ({exc}). "
                  f"Nothing after that step was done. You can retry with: python encore.py online --resume {run_id}")

    tracer.set_context(agent="orchestrator")
    if status is None:
        status, answer = box.finish(box.context + _evidence_messages(request, outputs), mode, note)
        if note is not None:
            status = "budget_exceeded"
        # The code, not the model, has the last word on status: a declined write is a finished request.
        # (L07, traces/20261205-122140_1b4b656c.jsonl:56: the model said "stuck" and the validator missed it.)
        publisher = outputs.get("publisher")
        if publisher is not None and publisher.declined and status == "stuck":
            tracer.log("status_corrected", was="stuck", now="answered", reason="the user declined the write")
            status = "answered"
    checkpoints.finish_run(run_id, status)
    tracer.log("pipeline_end", status=status, stages_done=sorted(outputs), steps_used=budget.used)
    tracer.clear_context()
    return status, answer
