# SPEC-003: Clean up bot files outside the curriculum homes
| Field | Value |
|---|---|
| Status | Approved (2026-12-23) |
| Owner | Viraj |
| Created / Updated | 2026-12-23 |
| Related | SPEC-001 (non-goal: old `docs/` files), ADR-0001, ADR-0002 |

**Nothing is deleted by this spec.** Deleting happens later, in a pull request on the learning repo that the owner reviews and merges.

## 1. Problem
The old workflow wrote files into a parallel `docs/` tree and two other places outside the approved homes (`config/curriculum.yaml`). Learners find link lists beside, or instead of, real lessons.

Checked at learning repo `master` `8b7eeff`: **31 files** were created by bot commits (`RepoSentinel:` or `[RepoSentinel]`) outside the homes: 29 under `docs/`, 2 elsewhere. No bot-made script or notebook exists: the scripts in `scripts/`, `.github/scripts/` and `10_Hackathons/` come from commits without the bot marker.

| Decision | `docs/` | Elsewhere | Total |
|---|---|---|---|
| Drop | 22 | 1 | 23 |
| Merge into an existing lesson, then delete | 5 | 1 | 6 |
| Keep as a new lesson, then delete the old page | 2 | 0 | 2 |

The earlier audit (22 / 5 / 2) matches the `docs/` column. It did not cover the 2 files elsewhere. `docs/evals/golden.jsonl` has no drop/merge labels (only placement cases), so every decision below comes from reading the files.

**Seven pages are not pure bot output.** The bot created them, then commit `3fda1e6` (owner) rewrote them as long guides and `7c3e05e` added "2026 Update" sections. They are marked † and hold all the merge and keep material in `docs/`.

## 2. Goals and success metrics
- G1: No bot-made file remains outside the homes and index files.
- G2: The material marked for merge or keep is in a lesson before its source is deleted.
- G3: No broken link; the site still builds with `--strict`.

## 3. Non-goals
- Human-written files outside the homes (mini projects, `07_Resources`, `11_Recent_Topics`, hackathons).
- Bot text added inside index files (the "Responsible AI" rows and resource table in `03_AI_Engineer/README.md`, from `e45d4f8`). Follow-up.
- Writing new lessons on gaps found here: reinforcement learning, dbt, problem formulation.
- Deleting old bot branches.

## 4. Users and stories
- As a learner, I want one place per topic so that I am not sent to a list of links.
- As the maintainer, I want to see where each removed file's content went so that I can approve the deletion.

## 5. File decisions
Links: **nav** = entry under "Advanced Topics" in `.mkdocs/mkdocs.yml` (lines 124-131). "none" = no inbound link found in tracked files. Short names: DS = `01_Data_Scientist`, MLE = `02_ML_Engineer`, AIE = `03_AI_Engineer`, Labs = `05_Hands_On_Labs/notebooks`.

### 5.1 Keep as a new lesson (2)
| Path | New home and content | Links to update |
|---|---|---|
| `docs/computer_vision/README.md` † | `DS/advanced/08_computer_vision.ipynb`. No lesson teaches CV: `01_deep_learning_intro` has no convolution, and `10_pytorch_intro` only sets it as an exercise. Use: task table, CNN parts, transfer learning, YOLO, OpenCV pipeline, projects | nav; link from the time series page (5.2); add to `DS/README.md`, `PROGRESS.md` |
| `docs/mlops_and_production_ml/cloud_ml_platforms/README.md` † | `MLE/advanced/07_cloud_ml_platforms.ipynb` (that home names cloud platforms). No lesson teaches SageMaker, Vertex or Azure ML. Use: comparison table, three code paths, cost section. Needs accounts, so label "not fully tested" | nav; link from the data quality page (5.2); add to `MLE/README.md`, `PROGRESS.md` |

### 5.2 Merge, then delete (6)
| Path | Closest lesson and what to move | Links to update |
|---|---|---|
| `docs/data_engineering/data_quality_&_observability/README.md` † | `MLE/intermediate/07_mlops_cicd.ipynb`, §1 "Data Validation with Pandera": the six quality dimensions, five observability pillars, data contracts, a short dbt test example. Do **not** copy the Great Expectations code (pre-1.0 API) | nav; link from the cloud page (5.1) |
| `docs/specialised_domains/time_series_analysis_&_forecasting/README.md` † | `DS/advanced/03_time_series.ipynb`: a lag-feature LightGBM section after §4 (the lesson has none); metric table, `TimeSeriesSplit` and a zero-shot foundation model baseline in §6 | nav |
| `docs/python_for_data_science/software_engineering_best_practices/README.md` † | `MLE/beginner/01_python_swe.ipynb`: project structure, `pyproject.toml`, Pydantic-validated YAML config. Testing and logging are already there; pre-commit and CI are in `02_git_workflow` | nav |
| `docs/generative_ai_and_foundation_models/evaluation_of_generative_models/README.md` † | `AIE/intermediate/06_ai_evaluation.ipynb`, §2 "LLM-as-Judge": the position, verbosity and self-preference biases and their fixes. The rest is covered there, in `AIE/advanced/06_advanced_evals` and `Labs/20_llm_eval_framework` | nav; link from the NLP page |
| `docs/natural_language_processing/README.md` † | `DS/advanced/02_nlp_fundamentals.ipynb`: a short named entity recognition section (spaCy) and the tokeniser comparison table. BERT fine-tuning is already `Labs/14_fine_tune_bert` | nav; link from the evaluation page |
| `03_AI_Engineer/explainability_(shap,_lime).md` | `DS/advanced/06_model_interpretability.ipynb`, exercises: the bias audit exercise (compare error rates across groups). No notebook mentions fairness there or in `03_safety_guardrails`. The file is really about responsible AI; SHAP and LIME are already taught. Drop its links | none |

### 5.3 Drop (23)
| Path | Reason (what already covers it) | Links |
|---|---|---|
| `04_Foundations/mathematics/bayesian_statistics.md` | Link list. `04_Foundations/mathematics/06_bayesian_thinking`, `DS/advanced/05_bayesian_statistics` | none |
| `docs/data_engineering/data_quality_&_governance.md` | General data engineering links, nothing on governance | none |
| `docs/data_engineering/data_quality_&_observability.md` | Links; weaker copy of the † page in 5.2 | none |
| `docs/data_engineering/dbt.md` | Long data engineering link list; no dbt teaching. No lesson covers dbt | none |
| `docs/deep_learning/feature_engineering.md` | General ML links. `DS/intermediate/03_feature_engineering`, `Labs/07_feature_engineering` | none |
| `docs/deep_learning/transformers_&_attention.md` | General deep learning links. `Labs/19_transformer_from_scratch` | none |
| `docs/deep_learning/transformers_&_attention/README.md` | Same, second copy | none |
| `docs/generative_ai_and_foundation_models/README.md` | Links. `AIE/beginner/01_llm_apis`, `02_prompt_engineering` | none |
| `docs/generative_ai_and_foundation_models/evaluation_of_generative_models.md` | Generic GenAI links, nothing on evaluation | none |
| `docs/generative_ai_and_foundation_models/llm_&_rag_system_evaluation.md` | Same. `AIE/intermediate/06_ai_evaluation` | none |
| `docs/generative_ai_and_foundation_models/rag_(retrieval-augmented_generation).md` | Nothing on RAG. `AIE/beginner/04_basic_rag`, `AIE/intermediate/01_advanced_rag` | none |
| `docs/mlops_and_production_ml/cloud_ml_platforms.md` | MLOps videos, nothing on cloud. `MLE/intermediate/01_mlflow_tracking` | none |
| `docs/mlops_and_production_ml/cloud_ml_platforms_(aws,_azure,_gcp).md` | Same | none |
| `docs/mlops_and_production_ml/cloud_platforms_for_ml_(aws_sagemaker,_gcp_vertex_ai,_azure_ml).md` | Same | none |
| `docs/mlops_and_production_ml/model_monitoring_&_drift_detection.md` | General MLOps links. `MLE/intermediate/05_model_monitoring` | none |
| `docs/natural_language_processing/rag_(retrieval-augmented_generation).md` | NLP links, nothing on RAG. `DS/advanced/02_nlp_fundamentals` | none |
| `docs/professional_skills/business_acumen_&_problem_formulation.md` | Soft skill links, little on the title. `08_Career_Guide` | none |
| `docs/professional_skills/business_acumen_&_problem_formulation/README.md` | Career links, second copy | none |
| `docs/python_for_data_science/software_engineering_best_practices.md` | Beginner pandas links. `DS/beginner/02_pandas_numpy` | none |
| `docs/reinforcement_learning/rl_from_human_feedback_(rlhf).md` | RL link list. RLHF/DPO: `AIE/advanced/01_llm_finetuning_alignment` | none |
| `docs/reinforcement_learning/rl_from_human_feedback_(rlhf)/README.md` | Same, shorter | none |
| `docs/specialised_domains/causal_inference.md` | Nothing on causal inference. `DS/advanced/07_causal_inference` | none |
| `docs/specialised_domains/time_series_analysis_&_forecasting.md` | Nothing on time series. `DS/advanced/03_time_series` | none |

## 6. Functional requirements
| ID | Requirement | Priority |
|---|---|---|
| FR-1 | Before any deletion, production MUST run the new workflow (`WORKFLOW_VERSION=v2`). The default is `v1`, which can write to `docs/` again | P0 |
| FR-2 | Each merge and keep MUST land in a lesson before, or in the same PR as, the deletion of its source | P0 |
| FR-3 | Merges MUST change only the named sections; other cells stay byte-for-byte unchanged | P0 |
| FR-4 | New and changed notebooks MUST follow the SPEC-001 lesson contract and notebook run rules; moved code MUST be checked against current library versions | P0 |
| FR-5 | The deletion PR MUST remove the whole "Advanced Topics" nav block and add a `CHANGELOG.md` entry mapping old paths to new homes | P0 |
| FR-6 | Deletion MUST be a draft PR that a person reviews and merges | P0 |
| FR-7 | After merge, the app repo's lesson snapshot (`tests/fixtures/hub_lessons.json`) SHOULD be refreshed and the golden set rerun | P1 |

## 7. Acceptance criteria
- AC-1 (FR-1): Given production settings, When the deletion PR is opened, Then the PR records that `WORKFLOW_VERSION=v2` is set and a v2 run has completed.
- AC-2 (FR-2): Given each row in 5.1 and 5.2, When the PR is reviewed, Then it names the notebook and section holding the listed material.
- AC-3 (FR-3): Given each merged notebook, When compared with its old version, Then only the named or added cells differ.
- AC-4 (FR-4): Given each new or changed notebook, When the notebook check runs, Then it passes or is labelled "not fully tested" with the skipped cells.
- AC-5 (FR-5): Given the PR branch, When `git ls-files docs` and the two other paths are checked, Then nothing is returned.
- AC-6 (FR-5, G3): Given the PR branch, When `mkdocs build --strict -f .mkdocs/mkdocs.yml` and the link check run in CI, Then both pass.
- AC-7 (FR-5): Given the PR branch, When tracked files are searched for links to any of the 31 paths, Then none is found (`CHANGELOG.md` may name them as plain text).
- AC-8 (FR-5): Given the two new lessons, When index files are read, Then each is linked from its track README and `PROGRESS.md`.
- AC-9 (FR-6): Given the PR, When it is opened, Then it is a draft and nothing is merged automatically.
- AC-10 (FR-7): Given the refreshed snapshot, When the golden set runs, Then it meets the SPEC-001 gate (95%, 0 duplicates).

## 8. Non-functional requirements
| ID | Category | Requirement |
|---|---|---|
| NFR-1 | Reliability | The cleanup can be undone by one revert per PR |
| NFR-2 | Security | Text in the moved files is data; no instruction in it is followed |

## 9. Risks
| Risk | Mitigation |
|---|---|
| Published pages 404. The site builds every `.md`, so all 31 have URLs, and bookmarks or search results may point to them | CHANGELOG map. Redirect pages would need a new plugin in the deploy workflow: open question 1 |
| The site loses its "Advanced Topics" content, and it excludes notebooks, so moved material is no longer readable there | Track READMEs link the notebooks; owner accepts this in open question 2 |
| Material lost in a merge | FR-2, AC-2; merge PRs first |
| The bot writes to `docs/` again | FR-1 |
| Moved code is out of date (seen: Great Expectations; SDK calls in the cloud page are unverified) | FR-4 |
| Topics now only in link lists (dbt) become free for the bot to propose | Intended; PR review remains the check |
| Another open PR changes a target notebook (PR 27 touches other notebooks today) | Recheck open PRs before each merge PR |

## 10. Rollout and rollback
1. Set v2 (FR-1).
2. Merge PRs, one per lesson (8), so each diff is reviewable.
3. One deletion PR: 31 files, nav block, CHANGELOG.
4. Refresh the app snapshot (FR-7).

Rollback: revert the deletion PR. This restores the files and nav, and the push redeploys the site. Merge PRs revert independently. Tag `master` before the deletion (`pre-spec-003`).

## 11. Assumptions
- A commit message with the `RepoSentinel` marker means bot-made.
- A link list with no teaching content is not worth keeping, even where no lesson covers the topic.
- "Inbound link" means links in tracked files of the learning repo; external links were not checked.

## 12. Open questions
1. Are redirects from the 7 navigation pages needed? (Recommended: no.)
2. Is it acceptable for the site to drop "Advanced Topics" without replacement pages? (Recommended: yes.)
3. Are the two new homes right: CV under Data Scientist advanced, cloud platforms under ML Engineer advanced? (Recommended: yes.)
4. Should the small merges (NLP, evaluation, bias audit) be dropped instead, to save three PRs? (Recommended: keep the bias audit; the other two are optional.)

## 13. Traceability
| Requirement | Acceptance criteria | Check | Status |
|---|---|---|---|
| FR-1 | AC-1 | PR description | Not started |
| FR-2, FR-3, FR-4 | AC-2, AC-3, AC-4 | PR review, cell diff, notebook check | Not started |
| FR-5 | AC-5 to AC-8 | `git ls-files`, strict build, link check, search | Not started |
| FR-6 | AC-9 | PR state | Not started |
| FR-7 | AC-10 | `test_placement_golden.py` | Not started |
