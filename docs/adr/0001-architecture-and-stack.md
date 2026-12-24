# ADR-0001: Explicit LangGraph workflow, with placement decided by code
- Status: Accepted. ADR-0004 records that the workflow was built without LangGraph nodes
- Date: 2026-12-23
- Deciders: Viraj
- Related: SPEC-001, ADR-0004

## Context
Files land in the wrong folders and lessons are shallow. The system reads untrusted web text and can write to a public repository. LangGraph, Postgres and Gemini are already in use.

## Options considered
### Option A: Patch the current agents
Pros: smallest change. Cons: one Markdown file per topic and snippet-only research remain. Cost: low. Risk: the output stays shallow.
### Option B: Explicit LangGraph nodes, with code gates between them
Pros: no new agent framework; each step is typed, testable and limited in what it can do. Cons: we write the research and repair loops ourselves. Cost: medium. Risk: more code to maintain.
### Option C: LangChain Deep Agents for research and writing
Pros: planning, file workspace and subagents are built in. Cons: a new dependency; broad tools in an agent that reads untrusted text; behaviour is harder to test. Cost: medium. Risk: higher token use and wider permissions.

## Decision
We choose Option B because the steps are known in advance and each needs different, narrow permissions. The model proposes a target; code decides the path.

## Consequences
- Positive: wrong-folder writes are blocked by code rather than by a prompt.
- Negative / accepted trade-offs: less flexible than a free-running agent. New homes must be added to `curriculum.yaml`.
- Follow-ups and revisit trigger: reconsider Deep Agents if research needs more than a fixed search, read and note loop.
