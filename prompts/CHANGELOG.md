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
