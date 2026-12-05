"""
Reflexion, production form (final project, Part 2B): when a step fails, a cheap model with its own
prompt says what went wrong and what to try instead, and every later step of the request sees it.

    reflections = reflexion.Reflections(request, allowed_tools, mode)   # one per request
    reflections.observe(name, arguments_json, result, history)          # after every tool result
    reflections.message()                                                # added to every model call

Failure detection fires on:
  (a) input_error / resource_error   a tool returned an input or resource error         (L06)
  (b) contradiction                  verify_recordings found that proposed songs don't exist
  (c) invalid_output                 a structured output failed validation: tool arguments that
                                     aren't valid JSON or don't match the schema, or a rejected
                                     final_answer (see reflect_on_rejected_answer)       (H10, B02)
  plus repeat                        the same tool with the same arguments again          (B08, L04)

Bounded: at most MAX_REFLECTIONS per request. If the same failure happens again after a reflection
(same tool, arguments, and error), the reflection was ignored: that is logged as reflection_ignored,
and no more reflections are spent on it. Fails open: if the reflection call errors, there is none.
Imports llm and tracer (leaf modules), never encore.py.
"""

import json
from pathlib import Path

import jsonschema
import requests

import llm
import tracer

PROMPT_PATH = Path(__file__).parent / "prompts" / "reflexion_v1.md"
MAX_REFLECTIONS = 3
MAX_RESULT_CHARS = 400          # of each earlier step, in the reflection call's input

REFLECTION_TOOL = {
    "type": "function",
    "function": {
        "name": "write_reflection",
        "description": "Say what went wrong in the failed step and what to try instead.",
        "parameters": {
            "type": "object",
            "properties": {
                "what_went_wrong": {"type": "string"},
                "try_instead": {"type": "string"},
            },
            "required": ["what_went_wrong", "try_instead"],
            "additionalProperties": False,
        },
    },
}
FORCE_REFLECTION = {"type": "function", "function": {"name": "write_reflection"}}

_prompt_text = None


def _prompt() -> str:
    global _prompt_text
    if _prompt_text is None:
        _prompt_text = PROMPT_PATH.read_text(encoding="utf-8")
    return _prompt_text


def _canonical(arguments_json: str) -> str:
    """The same arguments in any key order give the same text, so repeats are recognized."""
    try:
        return json.dumps(json.loads(arguments_json or "{}"), sort_keys=True)
    except json.JSONDecodeError:
        return arguments_json or ""


def detect(name: str, arguments: str, result: dict, earlier_calls: list[tuple[str, str]]) -> str | None:
    """Which failure (if any) this step shows. earlier_calls: (name, canonical arguments) before this one."""
    if result.get("success"):
        if (name, arguments) in earlier_calls:
            return "repeat"
        data = result.get("data") or {}
        if name == "verify_recordings" and data.get("not_found"):
            return "contradiction"
        return None

    error = result.get("error") or ""
    category = result.get("error_category")
    # A declined approval or a policy refusal is a decision, not a failed step: nothing to work around.
    if "declined" in error or error.startswith("Policy refusal:"):
        return None
    if error.startswith("Arguments for") or error.startswith("Bad arguments"):
        return "invalid_output"                         # the model's tool call didn't fit the schema
    if category == "input":
        return "input_error"
    if category == "resource":
        return "resource_error"
    return None                                         # transient: the loop retries; fatal: the loop stops


def _reflect(trigger: str, request: str, failed_step: str, error: str, steps: str,
             allowed_tools: list[str], prior: list[str], mode: str) -> dict | None:
    """One reflection call. Returns {what_went_wrong, try_instead}, or None if it failed (fail open)."""
    if prior:
        prior_text = "\n".join(prior)
    else:
        prior_text = "(none)"
    user_text = (f"REQUEST: {request}\n\nSTEPS SO FAR:\n{steps or '(none)'}\n\n"
                 f"FAILED STEP ({trigger}): {failed_step}\nERROR: {error}\n\n"
                 f"TOOLS ENCORE CAN USE: {', '.join(sorted(allowed_tools))}\n\n"
                 f"EARLIER REFLECTIONS IN THIS REQUEST:\n{prior_text}")
    try:
        message, meta = llm.chat([{"role": "system", "content": _prompt()},
                                  {"role": "user", "content": user_text}],
                                 mode, "cheap", [REFLECTION_TOOL], FORCE_REFLECTION)
        tracer.log("llm_call", purpose="reflection", success=True, **meta)
        arguments = json.loads(message["tool_calls"][0]["function"]["arguments"])
        jsonschema.validate(instance=arguments, schema=REFLECTION_TOOL["function"]["parameters"])
        return arguments
    except (requests.RequestException, KeyError, IndexError, TypeError,
            json.JSONDecodeError, jsonschema.ValidationError) as exc:
        tracer.log("reflection", trigger=trigger, success=False, message=f"{type(exc).__name__}: {exc}"[:300])
        return None


def reflect_on_rejected_answer(reason: str, raw_arguments: str, request: str, mode: str) -> str | None:
    """Trigger (c) in finish(): a final_answer that failed validation. Returns the tagged message, or None."""
    reflection = _reflect("invalid_output", request, f"final_answer({raw_arguments[:300]})", reason, "",
                          ["final_answer"], [], mode)
    if reflection is None:
        return None
    tracer.log("reflection", trigger="invalid_output", tool="final_answer", number=1,
               what_went_wrong=reflection["what_went_wrong"], try_instead=reflection["try_instead"])
    return (f"[REFLECTION 1] What went wrong: {reflection['what_went_wrong']} "
            f"Try instead: {reflection['try_instead']}")


class Reflections:
    """The reflections for ONE request: detection, the bounded reflection calls, and the message."""

    def __init__(self, request: str, allowed_tools: set[str], mode: str):
        self.request = request
        self.allowed_tools = sorted(allowed_tools)
        self.mode = mode
        self.reflections: list[str] = []          # the tagged messages, oldest first
        self.calls: list[tuple[str, str]] = []    # (tool, canonical arguments) of every step so far
        self.steps: list[str] = []                # one line per step, for the reflection call's input
        self.failures: set[tuple] = set()         # failures already reflected on

    def observe(self, name: str, arguments_json: str, result: dict) -> None:
        """Look at one tool result; reflect if it shows a failure."""
        arguments = _canonical(arguments_json)
        trigger = detect(name, arguments, result, self.calls)
        self.calls.append((name, arguments))
        if result.get("success"):
            outcome = json.dumps(result.get("data"))[:MAX_RESULT_CHARS]
        else:
            outcome = f"ERROR ({result.get('error_category')}): {result.get('error')}"
        self.steps.append(f"{name}({arguments}) -> {outcome}")
        if trigger is None:
            return

        if trigger == "contradiction":
            error = f"MusicBrainz could not find these proposed recordings: {result['data']['not_found']}"
        elif trigger == "repeat":
            error = "This exact call was already made in this request; its result is already in the conversation."
        else:
            error = result.get("error") or ""

        # The same failure again after reflecting on it: the reflection was ignored. Don't spend another.
        failure = (name, arguments, trigger, error)
        if failure in self.failures:
            tracer.log("reflection_ignored", trigger=trigger, tool=name, args=arguments[:300],
                       reflections_so_far=len(self.reflections))
            return
        if len(self.reflections) >= MAX_REFLECTIONS:
            tracer.log("reflection", trigger=trigger, tool=name, skipped=True,
                       message=f"limit of {MAX_REFLECTIONS} reflections reached for this request")
            return

        reflection = _reflect(trigger, self.request, f"{name}({arguments})", error,
                              "\n".join(self.steps[:-1]), self.allowed_tools, self.reflections, self.mode)
        if reflection is None:
            return
        self.failures.add(failure)
        number = len(self.reflections) + 1
        self.reflections.append(f"[REFLECTION {number}] What went wrong: {reflection['what_went_wrong']} "
                                f"Try instead: {reflection['try_instead']}")
        tracer.log("reflection", trigger=trigger, tool=name, args=arguments[:300], number=number,
                   what_went_wrong=reflection["what_went_wrong"], try_instead=reflection["try_instead"])

    def message(self) -> dict | None:
        """The system message every later model call in this request gets, or None if there are none."""
        if not self.reflections:
            return None
        return {"role": "system",
                "content": "Reflections on failed steps in this request. Follow them; do not repeat what failed.\n"
                           + "\n".join(self.reflections)}
