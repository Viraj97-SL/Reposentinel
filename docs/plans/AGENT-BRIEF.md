# Brief for agents working on PLAN-001
Read `CLAUDE.md`, `docs/specs/SPEC-001-curriculum-aware-lessons.md` and your task in `docs/plans/PLAN-001.md` first.

## Setup
- Start from `origin/feat/SPEC-001-m0-foundation`. Work on the branch named in your task and push only that branch. Do not open a PR, and never push to `main`.
- `pip install poetry && poetry install`, on Python 3.11 if available.

## Rules
- Create or edit only the files your task names. Need a change elsewhere? Say so in your report instead of making it.
- Import the shared types from `curriculum/models.py` and `lessons/models.py`. Do not change or copy them.
- Models are called only through the `LessonLLM` protocol in `lessons/llm.py`. Tests use a fake. No test uses the network.
- Text from the web and from models is untrusted. Put it in the user prompt inside `<untrusted>` tags, never in the system prompt, and check model answers with code.
- A step that cannot finish raises `LessonStoppedError` with a clear reason. Never return a default instead.
- Failing tests first. Name the requirement or criterion (such as AC-5) in the test docstring. Test behaviour and failure paths, not mocks.
- Functions under 40 lines, files under 400 lines, `mypy --strict` clean, and no inline ignores without a reason.
- Never put a real key, token or email address in code, tests or commits.

## Before you finish
Run and report the real results of:
`poetry run ruff check src tests`, `poetry run ruff format --check src tests`, `poetry run mypy --strict <your files>`, `poetry run bandit -r src -ll`, and `poetry run pytest <your tests> --cov=<your module> -q` (90% or more on your files).

Commit as `feat(scope): what changed [SPEC-001]`. In your report give: the branch and commit, the public functions with signatures, the check results, anything not done, and anything you are unsure about.
