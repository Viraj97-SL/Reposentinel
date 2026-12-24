# SPEC-004: Outdated lesson detector
| Field | Value |
|---|---|
| Status | Approved (2026-12-23) |
| Owner | Viraj |
| Created / Updated | 2026-12-23 |
| Related | SPEC-001 (FR-4, FR-8, FR-9), ADR-0002 |

## 1. Problem
The bot only chooses lessons to add or extend for coverage. Nothing tells it that a lesson teaches an API that no longer exists. SPEC-001 listed an "outdated-code detector" as a later spec.

Measured on `ai-ml-ds-learning-hub` at `8b7eeff` (2026-12-23), by static scans of 97 notebooks and 144 Markdown pages (290 fenced Python blocks, 6 of which do not parse). No notebook was executed.

**Removed or deprecated library APIs: 39 findings.**
- 10 findings in 3 notebooks that `deepen` can edit.
- 29 findings in 9 pages that it cannot (READMEs, `mini_projects/`, a migration guide). One of the 29 is a deliberate "before" example.

| File and cell (notebooks) | Code | Effect on current releases | Source |
|---|---|---|---|
| `03_AI_Engineer/intermediate/02_langchain_deep_dive.ipynb` cell 7 | `from langchain.output_parsers import ...` (twice) | Import fails | S1, S2 |
| same, cell 9 | `langchain.text_splitter`, `langchain.retrievers`, `langchain.retrievers.document_compressors` | Import fails | S1, S2 |
| same, cell 11 | `langchain.chains`, `langchain.chains.combine_documents` | Import fails | S1, S2 |
| same, cell 5 | `retriever.get_relevant_documents(query)` | Method is gone; fails when the retriever is called | S3 |
| `03_AI_Engineer/intermediate/05_llamaindex.ipynb` cell 11 | `KnowledgeGraphIndex` | Deprecated since 0.10.53; use `PropertyGraphIndex` | S4 |
| `03_AI_Engineer/beginner/05_deploy_ai_app.ipynb` cell 9 | `class Config:` in a `BaseSettings` model | Deprecated in Pydantic 2 | S5 |

`requirements.txt` asks for `langchain>=0.1.0`, so a new install gets 1.x (1.7.1, uploaded 2026-12-21). The 1.x package holds only `agents`, `chat_models`, `embeddings`, `mcp`, `messages`, `rate_limiters` and `tools`.

Strongest findings outside `deepen`'s reach (line numbers are where the code block starts):

| File | Code | Source |
|---|---|---|
| `03_AI_Engineer/intermediate/README.md` (L42 to L342, 13 findings) | legacy `langchain.*` imports, `AgentExecutor`, `create_react_agent` from `langchain.agents` | S1, S2 |
| `05_Hands_On_Labs/mini_projects/aie_01_qa_bot.md` (L31, L53) | `langchain.text_splitter`, `.chains`, `.memory`, `.schema` | S1, S2 |
| `05_Hands_On_Labs/mini_projects/aie_05_comparison.md` (L32) | `import google.generativeai` (deprecated 2025-11-30) | S6 |

**Retired or retiring model names: no lesson to fix today.**
- Code cells and Python blocks hold 16 old model string literals: 14 in `03_AI_Engineer/advanced/07_reasoning_models.ipynb` (cells 4, 6, 8) and 2 in migration guides.
- All 16 are deliberate. Cell 1 of that notebook says its simulated benchmarks and router keep 2025 names "on purpose". The guides show old code as the "before" case.
- `05_Hands_On_Labs/notebooks/21_model_migration_regression_eval.ipynb` cell 9 and `06_Interview_Prep/ai_engineer/01_llm_concepts.ipynb` cell 5 mention old models in a comment and a comparison table, also deliberately.
- Only one old name is passed to an SDK call: the "before" example in `openai_gpt4o_to_gpt6.md`.
- No Cohere import was found.

So a detector that matches model names anywhere would have been wrong 16 times out of 16. The names still matter: `gpt-4o` and `gpt-4o-mini` shut down on 2027-01-14 (S7).

## 2. Approaches compared
| Approach | Catches the examples above | Cost | False alarms | Upkeep |
|---|---|---|---|---|
| **A. Rules file + Python AST (chosen)** | All notebook and page findings | No model calls, services, keys or packages | Low if model rules look only at SDK call arguments | A person adds a rule with its source |
| B. ruff (`UP`, `NPY`, `PD`, `FAST`, `AIR`; tried 0.15.7) | None: 528 findings, mostly `NPY002` (397) and typing style | New runtime dependency | High for this goal | Low, but the rules are not ours |
| C. Run all notebooks and collect warnings | Import failures and `class Config` if the cell runs. Not `get_relevant_documents` or `KnowledgeGraphIndex` (never called). No Markdown | New workflow added by hand; installs and runs 97 notebooks | Third-party warning noise; key-gated cells are skipped | Workflow and environment upkeep |
| D. PyPI release data | None directly: a new version does not say what broke | Network calls | Very high | Low |

Decision: A. It reuses `read_cells`, `split_magics` and the AST walk in `lessons/packages.py`. Ruff's `banned-api` setting could express import rules, but not the call or model rules. C is a useful later check for breaks nobody has written a rule for.

## 3. Goals and success metrics
- G1: On the snapshot above, the detector reports all 10 notebook findings and no model finding in a notebook.
- G2: The best candidate reaches a draft PR through the existing `deepen` path.
- G3: A merged fix leaves none of its findings behind, and the detector does not pick that lesson again for them.
- G4: Every finding shown to the maintainer has a source URL and the date it was checked.

## 4. Non-goals
- Editing READMEs, `mini_projects/` or any page outside the approved homes. They are reported only.
- Finding outdated facts, prices, advice or diagrams in prose.
- Running every notebook, or reading PyPI release feeds.
- Writing rules automatically from web pages or model answers.
- Automatic merging, new services, new API keys, new runtime packages.

## 5. Users and stories
- As the maintainer, I want broken lessons fixed before new ones are added.
- As the maintainer, I want to see why a lesson was chosen, with the vendor's own page.
- As a learner, I want the imports in a lesson to work on today's releases.

**Glossary.** *Rule*: one known outdated name, with its replacement and source. *Finding*: one place a rule matches. *Severity*: `broken` (fails now), `scheduled` (has a future shutdown date) or `deprecated` (works, with a replacement named).

## 6. Functional requirements
| ID | Requirement | Priority |
|---|---|---|
| FR-1 | Rules MUST live in `config/outdated.yaml`, validated by a Pydantic model: id, kind (`import`, `name`, `method`, `class-config`, `model`), match, replacement, severity, source URL, checked date, optional effective date. A rule without a source URL and date MUST be rejected | P0 |
| FR-2 | Each run MUST scan notebook code cells and fenced Python blocks with the AST, without executing or importing anything. Comments, prose and saved output MUST NOT match | P0 |
| FR-3 | A `model` rule MUST match only a string literal passed as `model` or `model_name` to an SDK call or client constructor | P0 |
| FR-4 | Code MUST rank eligible lessons by worst severity, then earliest effective date, then number of findings, then path | P0 |
| FR-5 | For the top lesson, code MUST build the `deepen` work order without a model call: target, objectives naming each finding and its replacement, search queries, closest lesson. It MUST pass `place()` | P0 |
| FR-6 | The author MUST receive the findings with cell numbers and replacements. Unnamed cells stay unchanged (SPEC-001 FR-8) | P0 |
| FR-7 | Before the PR opens, code MUST rescan the draft. If a targeted finding remains, or a new finding appears, the lesson stops with that reason | P0 |
| FR-8 | Packages needed by a replacement MUST be approved and added to `requirements.txt` in the same PR. This needs `langchain-classic` in `KNOWN_PROJECTS` | P0 |
| FR-9 | The PR body MUST list each finding: cell, old name, replacement, source URL, checked date | P0 |
| FR-10 | A lesson with an open bot PR MUST be skipped. A fix that failed or was closed unmerged MUST NOT be retried for the same rules for 28 days | P0 |
| FR-11 | If no eligible lesson has a finding, the normal architect MUST run as today | P0 |
| FR-12 | Findings that cannot be edited MUST appear in the run email, grouped by file | P1 |
| FR-13 | The run email SHOULD name rules not checked for more than 90 days | P1 |
| FR-14 | The researcher SHOULD read each rule's source URL in addition to its search results | P1 |
| FR-15 | A flag MUST turn the detector on (`report` by default since SPEC-005 FR-9) | P0 |

## 7. Acceptance criteria
- AC-1 (FR-1): Given a rule with no source URL or checked date, When rules load, Then the run fails with the rule's id.
- AC-2 (FR-2): Given the snapshot fixtures, When scanned, Then the 10 notebook findings in section 1 are returned with path and cell.
- AC-3 (FR-2): Given an old name only in a comment, a Markdown cell or a printed string, When scanned, Then there is no finding.
- AC-4 (FR-3): Given `07_reasoning_models.ipynb`, When scanned, Then there is no model finding. Given `client.chat.completions.create(model="gpt-4o", ...)`, Then there is one.
- AC-5 (FR-4): Given the snapshot, When ranked, Then `02_langchain_deep_dive.ipynb` is first.
- AC-6 (FR-5): Given a finding in an eligible lesson, When the run chooses, Then the order is `deepen` on that path and the architect is not called.
- AC-7 (FR-6): Given a fix to cells 5, 7, 9 and 11, When applied, Then every other cell is byte-for-byte unchanged.
- AC-8 (FR-7): Given a draft that keeps one `langchain.chains` import, When checked, Then no PR opens and the reason names the cell.
- AC-9 (FR-8): Given a draft importing `langchain_classic`, When checked, Then the package is accepted and listed in `requirements.txt`.
- AC-10 (FR-9): Given a ready PR, Then each targeted finding appears in its body with a source link.
- AC-11 (FR-10): Given the fix was closed unmerged 7 days ago, When the run chooses, Then the next candidate is taken.
- AC-12 (FR-11): Given no eligible finding, When the run chooses, Then behaviour is the same as before this spec.
- AC-13 (FR-12): Given the README findings, When the run ends, Then the email lists them and no README is edited for them.
- AC-14 (FR-13): Given a rule checked 91 days ago, Then the email names it.
- AC-15 (FR-14): Given a rule's source cannot be fetched, When research runs, Then it continues with search results and records the failure.
- AC-16 (FR-15): Given the flag is off, When a run starts, Then no scan happens.
- AC-17 (NFR-1): Given the full snapshot, When scanned, Then it finishes within 10 seconds with zero model tokens.
- AC-18 (NFR-2): Given a malformed notebook or a code block that does not parse, When scanned, Then it is logged with its path and the scan continues.

## 8. Non-functional requirements
| ID | Category | Requirement |
|---|---|---|
| NFR-1 | Cost and speed | The scan uses no model tokens and takes under 10 seconds. A fix stays within SPEC-001's token limit |
| NFR-2 | Reliability | One unreadable file never hides the others, and is never silently skipped |
| NFR-3 | Security | Lesson code is parsed, never executed, on Railway. Rule source pages are untrusted text |
| NFR-4 | Observability | Finding counts, the chosen lesson and its rule ids are logged and stored with the run |

## 9. Interfaces and data
- New: `config/outdated.yaml`, `curriculum/outdated.py` (scan, rank, work order).
- Changed: `LessonWorkflow._choose` runs the detector before `propose`; `lessons/packages.py` approves `langchain-classic`; PR body and email.
- Data: rule ids stored with each lesson run, for FR-10. Additive only.
- First rules: the six APIs in section 1, `AgentExecutor` and the two `create_react_agent` imports, and the shutdown model IDs from S7 to S9.

## 10. Edge cases and failure modes
- A deliberate "before" example: rules support a per-file ignore with a reason. None is needed for notebooks today.
- A model name held in a variable or config default is missed by FR-3. Accepted to avoid false alarms.
- `get_relevant_documents` on a user's own class would match. The reviewer sees the diff, and an ignore can be added.
- The fix passes the scan but still fails to run: the existing runner and repair loop apply (SPEC-001 FR-9). Cells 7 and 11 are only partly run without an API key, though their imports do run.
- The reviewer rejects a narrow fix because of an old weakness elsewhere in the lesson: the lesson stops, and FR-10 moves on.
- A lesson with more findings than one edit can handle: the order names them all. FR-7 stops a partial fix.
- A rule is wrong: remove it and close the PR.
- Known limit: on a Markdown lesson, old code in a fence that is no longer marked as Python is not seen. The reviewer and the person merging are the check.
- Known limit: `%%` cells are not scanned. No lesson has one with an import today.
- The check is switched off while a repair is waiting to continue: the saved repair is dropped.

## 11. Assumptions
- Fixing a lesson that fails is worth more than one new lesson that week.
- A short hand-kept rules file is enough. These rules came from one scan, so breaks nobody has listed will be missed.
- Vendor shutdown dates apply to the learner's direct API use, not to Bedrock or other partner platforms.

## 12. Decisions (2026-12-23)
1. A fix may take the weekly slot (owner). It does for `broken` findings and for shutdowns within 30 days. Lessons with only deprecations are reported, not fixed.
2. Pages outside the approved homes are only reported.
3. LangChain fixes use a current API where a direct one exists, otherwise `langchain-classic`.
4. FR-10 is met without asking GitHub: any attempt of the last 28 days, whatever its result, stops the same rule on the same lesson. A merged fix leaves no finding, so nothing is lost.
5. FR-7 compares the draft with the original, so an old unreadable cell does not block a fix.
6. FR-14 pages are fetched by Tavily, never by our own server.
7. `gemini-2.5-pro` and `-flash` are `deprecated`: Google routes the calls to a newer model.
8. The report covers 26 page findings, not the 29 first estimated. A migration guide's "before" example is ignored on purpose; the other two could not be reproduced.

## 13. Rollout and rollback
1. `OUTDATED_LESSONS=report`: scan and email only.
2. `OUTDATED_LESSONS=fix`, with one supervised run on `02_langchain_deep_dive.ipynb`.

Rollback: turn the flag off. No schema is removed, and a bad fix is undone by closing or reverting its PR.

## 14. Traceability
| Requirement | Acceptance criteria | Tests | Status |
|---|---|---|---|
| FR-1 to FR-5, FR-8 | AC-1 to AC-5, AC-9 | `test_outdated_rules.py`, `test_outdated_scan.py` | Built |
| FR-5 to FR-7, FR-9, FR-11, FR-15 | AC-6 to AC-8, AC-10, AC-12, AC-16 | `test_lesson_repairs.py` | Built |
| FR-10 | AC-11 | `test_lesson_repairs.py`, `test_lesson_storage.py` | Built |
| FR-12, FR-13 | AC-13, AC-14 | `test_lesson_repairs.py` | Built |
| FR-14 | AC-15 | `test_lesson_repairs.py`, `test_researcher.py` | Built |
| NFR-1, NFR-2 | AC-17, AC-18 | `test_outdated_scan.py` | Built |

## Sources (all read 2026-12-23)
- S1 LangChain v1 migration guide: https://docs.langchain.com/oss/python/migrate/langchain-v1 (names chains and retrievers as moved to `langchain-classic`; it does not mention `text_splitter`)
- S2 `langchain` 1.x package contents: https://github.com/langchain-ai/langchain/tree/master/libs/langchain_v1/langchain and release data https://pypi.org/pypi/langchain/json
- S3 `BaseRetriever` source, with no `get_relevant_documents`: https://github.com/langchain-ai/langchain/blob/master/libs/core/langchain_core/retrievers.py
- S4 `KnowledgeGraphIndex` deprecation decorator: https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/indices/knowledge_graph/base.py
- S5 Pydantic migration guide: https://pydantic.dev/docs/validation/latest/get-started/migration/
- S6 Gemini libraries: https://aistudio.google.com/docs/libraries
- S7 OpenAI deprecations: https://developers.openai.com/api/docs/deprecations (`gpt-4o`, `gpt-4o-mini`: 2027-01-14; `gpt-3.5-turbo`, `o3-mini`: 2026-10-23; `o3`: 2026-12-11)
- S8 Anthropic model deprecations: https://platform.claude.com/docs/en/about-claude/model-deprecations (`claude-sonnet-4-5` retired 2026-11-30; `claude-opus-4-5` retires 2027-01-22)
- S9 Gemini deprecations: https://aistudio.google.com/docs/deprecations (`gemini-2.5-pro` and `-flash`: 2026-12-01, "earliest possible"; no entry for 1.5)
