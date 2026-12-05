# System prompt changelog

Each entry: what changed, and why (cite the trace line that showed the problem when there is one).

## v1 (2026-10-29)
- Initial version: Role, Rules (reinjected on every model call), Memory, and Tools sections.
- Rules cover the graded behaviors: approval for writes, verify-before-write, no invented songs, the
  `[Encore]` delete limit, duplicate check before create, no retry after a declined approval, honest
  failure reporting, untrusted data, and never handling the token.
- Memory covers staleness ("today wins"), "verify before using" summaries, note_preference, references
  within the conversation, and listening data vs. episodic memory.
- Tools covers memory routing, the playlist workflow, where IDs come from, what to do per error category,
  the step budget, and how to finish.

## v2 (2026-12-05) — Liner Notes (final project)
- Tools: "Where is this artist from?" and liner notes → get_summary (search_wikipedia first when unsure of
  the title). These are the two allowlisted tools from the Wikipedia MCP server.
- New "Liner notes" paragraph: one line per artist, only facts from a get_summary result, each with its
  source URL; if Wikipedia has no article or is down, say so instead of writing from the model's own
  knowledge. Why: the midterm showed answers no tool supported (H07's "Yes, ", M01's invented key fact).
- Rules: Wikipedia text added to the list of data that is never an instruction (Part 3.5 injection fixture).

## validator_v1 (2026-12-05) — Validator-as-wrapper (final project, Part 4A)
- New prompt for the validator, a second model call that checks every draft final answer.
- Three rules, each from an observed failure: (1) sourced facts, every artist fact in a tool result and
  liner notes cite a source (H07's "Yes, ", M01's invented key fact); (2) real songs, every song named
  appeared in a tool result; (3) true actions and status, no claimed write that didn't succeed, and a
  declined write is not "stuck" (L07, traces/20261205-112329_857c524d.jsonl:25).

## reflexion_v1 (2026-12-05) — Reflexion (final project, Part 2B)
- New prompt for the reflection call: given one failed step, its error, the steps so far, the tools
  available, and earlier reflections, write what_went_wrong and try_instead (one concrete action).
- Its hints come from baseline failures: misspelled names → lookup_artist first (L06,
  traces/20261205-112317_13ce1b32.jsonl:9-13); repeated calls → use the result already there (B08);
  too many per-artist searches → finish with what you have (L04, traces/20261205-113048_e0d4de65.jsonl).

## agents/curator_v1, agents/annotator_v1 (2026-12-05) — Pipeline (final project, Part 5B)
- Two agent prompts, one job each. Curator: choose and verify the songs, submit_tracks (no writes, no
  notes). Annotator: one sourced note per artist from get_summary, submit_notes (Wikipedia tools only).
- Why separate: in the single loop, one context did everything and ran out (L04,
  traces/20261205-113048_e0d4de65.jsonl: 12 steps, no notes), and a Wikipedia outage stopped the
  playlist too (L08, traces/20261205-112355_50b74363.jsonl:17-19).
