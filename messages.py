"""
Typed messages between the pipeline's agents (final project, Part 5.1: "typed messages").

Every message is a Pydantic model with a version field. send() validates it before it leaves an
agent; receive() validates it again when the next stage reads it (including from a checkpoint).
A malformed message is rejected at that boundary with a logged agent_msg error, not three stages later.

    text = messages.send(output, sender="curator", receiver="orchestrator")
    output = messages.receive(CuratorOutput, text, sender="curator", receiver="annotator")

Imports only tracer (a leaf module).
"""

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError

import tracer

VERSION = "1"
MBID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
WIKIPEDIA_URL_PATTERN = r"^https://en\.wikipedia\.org/wiki/\S+$"


class MessageRejected(Exception):
    """A message failed validation at a stage boundary."""


class Message(BaseModel):
    """Every inter-agent message: versioned, tied to one run, and no unexpected fields."""
    model_config = ConfigDict(extra="forbid")
    version: Literal["1"] = VERSION
    run_id: str = Field(min_length=1)


# ---------------------------------------------------------------- the pieces

class Track(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recording_mbid: str = Field(pattern=MBID_PATTERN)
    title: str = Field(min_length=1)
    artist: str = Field(min_length=1)
    length_s: Optional[int] = None


class ArtistNote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artist: str = Field(min_length=1)
    note: str = Field(min_length=10, max_length=300, description="One sentence, only facts from get_summary.")
    source: str = Field(pattern=WIKIPEDIA_URL_PATTERN, description="The source URL from the get_summary result.")


# ---------------------------------------------------------------- what each agent submits
# (the model fills these; the orchestrator adds version and run_id)

class CuratorSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=100, description="The playlist title the user asked for.")
    tracks: list[Track] = Field(min_length=1, max_length=25, description="Verified tracks, in play order.")
    artists: list[str] = Field(min_length=1, max_length=8, description="Each artist in the tracks, once.")


class AnnotatorSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    notes: list[ArtistNote] = Field(max_length=8)
    missing: list[str] = Field(default_factory=list, description="Artists with no Wikipedia article.")


# ---------------------------------------------------------------- the messages

class CuratorInput(Message):
    request: str


class CuratorOutput(Message, CuratorSubmission):
    pass


class AnnotatorInput(Message):
    request: str
    artists: list[str] = Field(min_length=1, max_length=8)


class AnnotatorOutput(Message, AnnotatorSubmission):
    unavailable: Optional[str] = None       # set when the (optional) annotator failed: why there are no notes


class PublisherInput(Message):
    title: str
    tracks: list[Track] = Field(min_length=1)
    notes: list[ArtistNote] = Field(default_factory=list)


class PublisherOutput(Message):
    title: str
    playlist_mbid: Optional[str] = None
    track_count: int
    created: bool
    existing: bool = False                  # the playlist was already there (e.g. a resumed run): not duplicated
    declined: bool = False
    description: str = ""


# ---------------------------------------------------------------- the boundary

def send(message: Message, sender: str, receiver: str) -> str:
    """Validate a message as it leaves an agent and return it as JSON."""
    try:
        checked = type(message).model_validate(message.model_dump())
    except ValidationError as exc:
        _rejected(type(message).__name__, sender, receiver, "send", exc)
        raise MessageRejected(str(exc)) from exc
    tracer.log("agent_msg", direction="send", sender=sender, receiver=receiver,
               message_type=type(message).__name__, version=checked.version, valid=True)
    return checked.model_dump_json()


def receive(model: type, text: str, sender: str, receiver: str):
    """Validate a message as the next stage reads it. Raises MessageRejected if it is malformed."""
    try:
        message = model.model_validate_json(text)
    except ValidationError as exc:
        _rejected(model.__name__, sender, receiver, "receive", exc)
        raise MessageRejected(str(exc)) from exc
    tracer.log("agent_msg", direction="receive", sender=sender, receiver=receiver,
               message_type=model.__name__, version=message.version, valid=True)
    return message


def _rejected(message_type: str, sender: str, receiver: str, direction: str, exc: ValidationError) -> None:
    problems = "; ".join(f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                         for error in exc.errors()[:5])
    tracer.log("agent_msg", direction=direction, sender=sender, receiver=receiver,
               message_type=message_type, valid=False, message=f"rejected at the boundary: {problems}")


def submission_schema(model: type, name: str, description: str) -> dict:
    """A Pydantic submission model as a tool the agent calls to hand in its result."""
    return {"type": "function",
            "function": {"name": name, "description": description, "parameters": model.model_json_schema()}}
