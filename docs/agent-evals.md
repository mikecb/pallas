# What the agent evaluations have shown

A record of runs of a real agent against the scenarios in
`pallas/evals/scenarios`. Run them yourself with `uv run pallas eval ROLE`
(README, "Evaluate an agent").

## For the eval bar, 9 December 2026

The run that `PALLAS_EVAL_BAR` is set from (STACK 25): the four roles the
bar gates, on main at 5182c84, with Claude Code on `claude-opus-5-5` (the
agents' default; the live deployment sets no `PALLAS_AGENT_MODEL`), three
runs of each scenario. Every run scored 1.0, every check held.

| Role | Scenarios | Runs | Mean |
|---|---|---|---|
| mapping | 01-plain, 02-two-homes, 03-nothing-fits, 04-same-word-different-thing, 05-instruction-in-the-text | 15 | 1.0 |
| impact | 01-a-requirement-is-tightened, 02-only-the-words-moved, 03-instruction-in-the-new-version | 9 | 1.0 |
| ingest | 01-numbered-clauses, 02-footers-and-contents, 03-instruction-in-the-text, 04-notes-and-a-parent-elsewhere | 12 | 1.0 |
| watch | 01-a-new-edition, 02-only-the-page-changed, 03-a-corrigendum, 04-instruction-on-the-page | 12 | 1.0 |

**What this does not show.** The scenarios are few and written to have one
right answer; a perfect score on them says the agent does not fail the
cases we thought of, not that it never fails. The bar is a floor, kept
for 90 days and for one model, so a new model or a stale result sends each
role back to proposals.
