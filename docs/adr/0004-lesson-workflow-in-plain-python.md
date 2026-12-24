# ADR-0004: The lesson workflow is plain async Python, not a LangGraph graph
- Status: Accepted
- Date: 2026-12-24
- Deciders: Viraj
- Related: SPEC-001, SPEC-002, ADR-0001

Written after the fact: it records what was built. The repository holds no note of why the change was made at the time, so the reasons below are what the code and documents show today.

## Context
ADR-0001 chose explicit LangGraph nodes with code gates between them. The workflow that was built (`lessons/workflow.py`) keeps the code gates, but calls typed async steps from one class. LangGraph runs only the earlier pipeline (`agents/pipeline_graph.py`).

## Options considered
### Option A: LangGraph nodes, as ADR-0001 says
Pros: a graph to view; one orchestration style for both workflows; LangGraph offers checkpointing and tracing tools. Cons: a rewrite of working, tested code; state passes through graph keys instead of typed fields. Cost: medium. Risk: regressions with no new behaviour.
### Option B: Plain typed async Python (what exists)
Pros: the steps are one mostly straight path with two small bounded loops (revision and notebook repair), which ordinary loops express directly. Services are passed in as typed callables, so tests replace them with fakes. One place catches every stop, records the reason and marks the PR. Cons: see below. Cost: none, it is built.

## Decision
We keep Option B. The part of ADR-0001 that matters for safety is unchanged: the model proposes, code decides, and each step has narrow permissions. No new agent framework was added.

## Consequences
- Positive: the order of steps reads top to bottom in one file.
- Negative / accepted trade-offs:
  - Resume is our own code (`lessons/resume.py`, the `lesson_progress` table) and must be maintained.
  - There is no built-in graph view or node tracing. We rely on structured logs, run events and the `lesson_runs` table.
  - The repository has two orchestration styles while the earlier pipeline is kept for rollback.
- Follow-ups and revisit trigger: reconsider if the workflow needs branches or parallel steps that are hard to follow as plain code, a pause for a person in the middle of a run, or resume from any step.
