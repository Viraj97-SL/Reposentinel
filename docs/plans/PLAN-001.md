# PLAN-001: Curriculum-aware lesson workflow
| Field | Value |
|---|---|
| Status | Approved |
| Spec | SPEC-001 (Approved 2026-12-23) |
| Decisions | ADR-0001, ADR-0002 (Accepted 2026-12-23) |

## Approach
New code sits beside the current agents in two packages, behind `WORKFLOW_VERSION` (`v1` or `v2`). Models propose; plain code decides paths, edits and publishing.

```
repo map > architect > placement > researcher > author > contract check
  > reviewer > integrator > draft PR > run in Actions > ready PR + email
```
The reviewer can send a lesson back once. A failed notebook run goes back to the author at most twice.

## Affected modules
- New `curriculum/`: `models`, `homes`, `repo_map`, `architect`, `placement`
- New `lessons/`: `researcher`, `author`, `notebook_edit`, `contract`, `reviewer`, `integrator`, `runner`, `workflow`
- New `config/curriculum.yaml`
- Changed: `github_client` (draft PRs, one commit for all files, Actions results), `content_scout` (full source text), `llm_factory` (hard token limit), `settings`, `email_gateway`, `state_store`, `content_safety` (allow `.ipynb` in approved homes)

## Data and API changes
- New table `lesson_runs`: work order, sources, scores, run result, cost. Only added; nothing existing changes.
- No API changes. The approval endpoints stay for v1.
- Learning repo: new `run-lessons.yml`, delivered as its own PR.

## Tasks
Each is under half a day, starts with failing tests and ends with the CLAUDE.md checks.

### M0: foundation
- [x] T0.1 Format 36 files, as a formatting-only change
- [x] T0.2 Fix 70 strict-typing errors
- [x] T0.3 Split `orchestrator.py` (782 lines), no behaviour change
- [x] T0.4 CI: add format, strict typing and gitleaks (the Postgres service came with T2.9)

### M1: right folder, no duplicates
- [x] T1.1 Models and `curriculum.yaml` with homes and index files (FR-3)
- [x] T1.2 Repo map from notebooks and Markdown (FR-1, AC-1)
- [x] T1.3 Placement: approved homes, numbering, duplicate check (FR-3 to FR-5, AC-3 to AC-5)
- [x] T1.4 Architect with checked work orders (FR-2, AC-2)
- [x] T1.5 Golden set of 30 placement cases, and a baseline report

### M2: complete, tested lessons
- [x] T2.1 Hard token and time limits (NFR-1, NFR-5, AC-17, AC-18)
- [x] T2.2 Researcher: full text, saved notes, 3-source minimum (FR-6, AC-6)
- [x] T2.3 Notebook contract check and safe cell edits (FR-7, FR-8, AC-7, AC-8)
- [x] T2.4 Author for create and deepen (FR-7, FR-8)
- [x] T2.5 Reviewer, rubric and planted-error set (FR-11, AC-11)
- [x] T2.6 Integrator for README, PROGRESS, CHANGELOG and site menu (FR-12, AC-12)
- [x] T2.7 Draft PR publishing in one commit (FR-13, AC-13)
- [x] T2.8 `run-lessons.yml` for the learning repo, and the results reader (FR-9, FR-10, AC-9, AC-10)
- [x] T2.9 Join the steps behind the flag; storage and failure paths (FR-14, NFR-3, NFR-4, AC-14, AC-16, AC-19)
- [x] T2.10 Injection tests and security review (NFR-2, AC-15)

### M3: go live
- [x] T3.1 Supervised live runs: ten instead of two, up to 7 minutes and $0.02 to $0.42 each ([report](../evals/reports/2026-12-23-reviewer.md))
- [x] T3.2 Make v2 the default; update README and threat model

## Who does what
- Sonnet cloud agents write the code, one task and one branch each. T0.1 was done in the main session.
- Tasks run in parallel only when they touch different files: T1.2 with T1.3, then T2.2, T2.3, T2.5 and T2.6.
- I review every branch, rerun all checks and combine them into one PR per milestone.
- **[STOP]** You merge each milestone PR. Merging deploys to Railway, with v2 switched off until M3.

## New dependencies
| Package | Why | Licence |
|---|---|---|
| `nbformat` | Read, write and validate notebooks (Jupyter project) | BSD-3 |
| `hypothesis` (dev) | Property tests for notebook edits and paths | MPL-2.0 |

`nbclient` (BSD-3) is installed only inside the learning repo's workflow.

## Risks
| Risk | Response |
|---|---|
| Lessons read well but are wrong | Source notes, separate reviewer, planted-error tests, your review |
| Repairs exceed 45 minutes | Repair limits; the PR stays a draft with the error shown |
| Duplicate check too strict or too loose | Tune on the golden set before going live |
| Agents' code drifts from the spec | One reviewer, acceptance tests named in advance |

## Rollback
Set `WORKFLOW_VERSION=v1`. Each milestone is one PR that can be reverted.

## Threat model impact
New boundary: draft PR to GitHub Actions. New token permission: Actions read. Both are already listed in THREAT_MODEL.md.
