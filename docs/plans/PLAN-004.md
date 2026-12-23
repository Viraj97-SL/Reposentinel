# PLAN-004: Outdated lesson detector
| Field | Value |
|---|---|
| Status | Approved |
| Spec | SPEC-004 (Approved 2026-12-23) |

## Tasks
- [x] T1 Rules file and scanner (FR-1 to FR-5, FR-8): `config/outdated.yaml`, `curriculum/outdated.py`
- [x] T2 Choose, check and report (FR-6, FR-7, FR-9 to FR-13, FR-15): `lessons/repairs.py`, `lessons/workflow.py`, `OUTDATED_LESSONS`
- [x] T3 Read the vendor's page first (FR-14): `lessons/sources.py`
- [x] T4 One supervised run in `fix` mode: the LangChain lesson, learning-repo PR 37, 2 minutes and $0.07

## Data and API changes
- No schema change. Rule ids are stored inside `lesson_runs.work_order_json`.
- No new packages in this repository. Lessons may now import `langchain_classic`.

## Risks
| Risk | Response |
|---|---|
| A rule is wrong | Every rule has a source; a person reviews each pull request |
| The same lesson takes every slot | 28 days before the same rule is tried again |
| The reviewer rejects a small fix because of older faults | The lesson stops and the next run moves on; check this in T4 |
