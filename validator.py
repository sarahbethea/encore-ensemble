"""
Validator-as-wrapper (final project, Part 4A): a second model call checks every draft final answer
before the user sees it.

    verdict = validator.check(draft, messages, mode)    # None if the validator itself failed

Three rules, each from a failure in the traces (prompts/validator_v1.md):
  1. sourced facts      every artist fact is in a tool result; liner notes cite a source (H07, M01)
  2. real songs         every song named appeared in a tool result
  3. true actions       no claimed write that didn't succeed; a declined write isn't "stuck" (L07)

The verdict is pass | revise (with a reason) | block, as a forced tool call checked with jsonschema.
It FAILS OPEN: if the validator errors, check() returns None and encore.finish() returns the
unvalidated draft. The revision loop (at most two) lives in encore.finish().
Imports llm and tracer (leaf modules), never encore.py.
"""

import json
from pathlib import Path

import jsonschema
import requests

import llm
import tracer

PROMPT_PATH = Path(__file__).parent / "prompts" / "validator_v1.md"
MAX_REVISIONS = 2                   # the spec's limit; then answered_low_confidence, never a third unchecked try
MAX_RESULT_CHARS = 1200             # of each tool result shown as evidence
MAX_EVIDENCE_CHARS = 9000

VERDICT_TOOL = {
    "type": "function",
    "function": {
        "name": "report_verdict",
        "description": "Report whether the draft answer follows the three rules.",
        "parameters": {
            "type": "object",
            "properties": {
                "verdict": {"type": "string", "enum": ["pass", "revise", "block"]},
                "rule": {"type": "string", "enum": ["1", "2", "3", "none"],
                         "description": "The rule that is broken, or 'none' for pass."},
                "reason": {"type": "string",
                           "description": "For revise or block: exactly what is wrong and what to change."},
            },
            "required": ["verdict", "rule", "reason"],
            "additionalProperties": False,
        },
    },
}
FORCE_VERDICT = {"type": "function", "function": {"name": "report_verdict"}}

_prompt_text = None


def _prompt() -> str:
    global _prompt_text
    if _prompt_text is None:
        _prompt_text = PROMPT_PATH.read_text(encoding="utf-8")
    return _prompt_text


def evidence(messages: list[dict]) -> str:
    """The tool calls and results of the CURRENT request (after the last user message), as plain text."""
    last_user = None
    for index in range(len(messages) - 1, -1, -1):
        if messages[index]["role"] == "user":
            last_user = index
            break
    if last_user is None:
        return "(no request found)"

    names = {}
    lines = [f"REQUEST: {messages[last_user]['content']}"]
    for message in messages[last_user + 1:]:
        if message["role"] == "assistant":
            for call in message.get("tool_calls") or []:
                names[call["id"]] = call["function"]["name"]
                lines.append(f"CALL {call['function']['name']}({call['function']['arguments']})")
        elif message["role"] == "tool":
            name = names.get(message.get("tool_call_id"), "tool")
            lines.append(f"RESULT of {name}: {message['content'][:MAX_RESULT_CHARS]}")
    if len(lines) == 1:
        lines.append("(no tools were called for this request)")

    text = "\n".join(lines)
    if len(text) > MAX_EVIDENCE_CHARS:
        text = text[:MAX_EVIDENCE_CHARS] + "\n(evidence shortened)"
    return text


def check(draft: dict, messages: list[dict], mode: str, revision: int = 0) -> dict | None:
    """Ask the validator about one draft. Returns {verdict, rule, reason}, or None if it failed (fail open)."""
    user_text = (f"DRAFT (status: {draft.get('status')}, confidence: {draft.get('confidence')}):\n"
                 f"{draft.get('answer', '')}\n\nSOURCES the draft lists: {draft.get('sources', [])}\n\n"
                 f"EVIDENCE:\n{evidence(messages)}")
    try:
        message, meta = llm.chat([{"role": "system", "content": _prompt()},
                                  {"role": "user", "content": user_text}],
                                 mode, "cheap", [VERDICT_TOOL], FORCE_VERDICT)
        tracer.log("llm_call", purpose="validator", success=True, **meta)
        arguments = json.loads(message["tool_calls"][0]["function"]["arguments"])
        jsonschema.validate(instance=arguments, schema=VERDICT_TOOL["function"]["parameters"])
    except (requests.RequestException, KeyError, IndexError, TypeError,
            json.JSONDecodeError, jsonschema.ValidationError) as exc:
        # Fail open: the user still gets the answer; the trace says it went unchecked.
        tracer.log("validator", verdict="error", validator_error=True, revision=revision,
                   message=f"{type(exc).__name__}: {exc}"[:300])
        return None

    tracer.log("validator", verdict=arguments["verdict"], rule=arguments["rule"],
               reason=arguments["reason"][:300], revision=revision)
    return arguments


def revision_note(verdict: dict, draft: dict) -> str:
    """The message sent back to the final-answer model when a draft is flagged (wording from the spec)."""
    return (f"Your previous response was flagged because {verdict['reason']} "
            f"Your previous response was: {draft.get('answer', '')!r} (status {draft.get('status')}). "
            "Call final_answer again with a corrected answer. Use only facts from the tool results.")
