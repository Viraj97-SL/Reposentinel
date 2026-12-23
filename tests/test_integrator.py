"""Index file updates (FR-12, AC-12)."""

from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from reposentinel.curriculum.homes import load_curriculum
from reposentinel.curriculum.models import Home, Operation, PlacedOrder, WorkOrder
from reposentinel.curriculum.repo_map import linked_paths
from reposentinel.lessons.integrator import integrate
from reposentinel.lessons.models import LessonDraft, LessonStoppedError

HUB = Path(__file__).parent / "fixtures" / "hub"
MKDOCS = ".mkdocs/mkdocs.yml"


def hub() -> dict[str, str]:
    return {
        p.relative_to(HUB).as_posix(): p.read_bytes().decode("utf-8")
        for p in HUB.rglob("*")
        if p.is_file()
    }


def home(folder: str) -> Home:
    return next(h for h in load_curriculum().homes if h.path == folder)


def lesson(
    folder: str = "03_AI_Engineer/intermediate",
    title: str = "Query Rewriting",
    operation: Operation = Operation.CREATE,
    packages: tuple[str, ...] = (),
    name: str | None = None,
) -> tuple[PlacedOrder, LessonDraft]:
    target = home(folder)
    suffix = "md" if target.format == "markdown" else "ipynb"
    path = f"{folder}/{name or f'09_new.{suffix}'}"
    order = WorkOrder(
        operation=operation,
        title=title,
        objectives=("a", "b"),
        closest_lessons=("x",),
        rationale="r",
        search_queries=("q",),
    )
    placed = PlacedOrder(order=order, path=path, format=target.format, home=target)
    draft = LessonDraft(path=path, format=target.format, content="c", packages=packages)
    return placed, draft


def assert_only_additions(before: str, after: str) -> None:
    """Every original line survives, in order, byte for byte."""
    remaining = iter(after.splitlines(True))
    for line in before.splitlines(True):
        if "(1)" in line or "1 Must-Know" in line:
            continue
        assert any(line.rstrip("\r\n") == new.rstrip("\r\n") for new in remaining), line


@pytest.mark.parametrize(
    "folder",
    [
        "03_AI_Engineer/intermediate",
        "04_Foundations/statistics",
        "05_Hands_On_Labs/notebooks",
        "11_Recent_Topics/paper_digests",
    ],
)
def test_create_links_readme_and_progress(folder: str) -> None:
    """AC-12: the track README and PROGRESS.md link to the new lesson."""
    files = hub()
    placed, draft = lesson(folder)
    changed = integrate(placed, draft, files)
    for index in (*placed.home.index_files, "PROGRESS.md"):
        assert placed.path in linked_paths(index, changed[index])
        assert_only_additions(files[index], changed[index])
    assert f"`{placed.path}`" in changed["CHANGELOG.md"]


def test_track_row_goes_in_the_matching_phase_table() -> None:
    """FR-12: the row follows the phase table's columns."""
    readme = integrate(*lesson(), hub())["03_AI_Engineer/README.md"]
    row = "| — | Query Rewriting | [Query Rewriting](intermediate/09_new.ipynb) | — |\n"
    assert "| Hybrid search |\n" + row in readme


def test_lab_row_uses_filename_label_in_intermediate_table() -> None:
    """FR-12: the labs README has its own columns."""
    readme = integrate(*lesson("05_Hands_On_Labs/notebooks"), hub())["05_Hands_On_Labs/README.md"]
    row = "| [09_new.ipynb](notebooks/09_new.ipynb) | Query Rewriting | — | — |\n"
    assert "| DS |\n" + row + "\n### Advanced Level" in readme


def test_digest_row_and_counts() -> None:
    """FR-12: digest table columns, and counts in headings."""
    changed = integrate(*lesson("11_Recent_Topics/paper_digests"), hub())
    readme = changed["11_Recent_Topics/paper_digests/README.md"]
    assert "| **Query Rewriting** | — | — | [→ Read](09_new.md) |" in readme
    assert "### 2 Must-Know Papers" in readme
    assert "### Paper Digests (2)" in changed["PROGRESS.md"]


def test_readme_without_list_gets_lessons_section_before_navigation() -> None:
    """FR-12: a short Lessons list, outside code fences."""
    changed = integrate(*lesson("04_Foundations/statistics"), hub())
    readme = changed["04_Foundations/statistics/README.md"]
    assert "## Lessons\n\n- [Query Rewriting](09_new.ipynb)\n\n---\n\n*Back to: [Main" in readme
    files = {**hub(), **changed}
    again = integrate(*lesson("04_Foundations/statistics", "Second", name="10_b.ipynb"), files)
    second = again["04_Foundations/statistics/README.md"]
    assert second.count("## Lessons") == 1
    assert "(09_new.ipynb)\n- [Second](10_b.ipynb)\n" in second


def test_markdown_lesson_joins_site_menu() -> None:
    """FR-12: mkdocs.yml is edited as text."""
    files = hub()
    changed = integrate(*lesson("11_Recent_Topics/paper_digests"), files)
    added = "          - Query Rewriting: 11_Recent_Topics/paper_digests/09_new.md\n"
    assert changed[MKDOCS] == files[MKDOCS].replace("  - Changelog", added + "  - Changelog")


def test_notebook_never_joins_site_menu() -> None:
    """FR-12: the site excludes notebooks."""
    assert MKDOCS not in integrate(*lesson(), hub())


def test_changelog_unreleased_created_then_reused() -> None:
    """FR-12: Unreleased sits above the newest version and is reused."""
    files = hub()
    first = integrate(*lesson(), files)["CHANGELOG.md"]
    assert first.index("## [Unreleased]") < first.index("## [3.3.0]")
    files["CHANGELOG.md"] = first
    second = integrate(*lesson(name="10_b.ipynb", title="Bbbb"), files)["CHANGELOG.md"]
    assert second.count("## [Unreleased]") == 1
    assert second.count("### Added") == 2
    assert second.index("10_b.ipynb") < second.index("## [3.3.0]")


def test_deepen_only_touches_changelog() -> None:
    """FR-12: deepen adds one CHANGELOG line."""
    placed, draft = lesson(operation=Operation.DEEPEN)
    changed = integrate(placed, draft, hub())
    assert list(changed) == ["CHANGELOG.md"]
    assert "### Changed" in changed["CHANGELOG.md"]


@pytest.mark.parametrize("folder", ["04_Foundations/statistics", "11_Recent_Topics/paper_digests"])
@pytest.mark.parametrize("operation", list(Operation))
def test_second_run_changes_nothing(folder: str, operation: Operation) -> None:
    """FR-12: running twice adds no duplicates."""
    placed, draft = lesson(folder, operation=operation, packages=("rank-bm25>=0.2",))
    files = hub()
    files.update(integrate(placed, draft, files))
    assert integrate(placed, draft, files) == {}


def test_crlf_and_missing_final_newline_are_kept() -> None:
    """FR-8/FR-12: untouched lines keep their endings."""
    files = {k: v.replace("\n", "\r\n").removesuffix("\r\n") for k, v in hub().items()}
    changed = integrate(*lesson("11_Recent_Topics/paper_digests", packages=("x-lib",)), files)
    for path, text in changed.items():
        assert "\n" not in text.replace("\r\n", ""), path
        assert_only_additions(files[path], text)


def test_hostile_title_is_neutralised() -> None:
    """AC-15: a title cannot add links, HTML, table cells or lines."""
    title = "x](https://evil.io) | <img src=y>\n## H [z](//e.io) &lt; `"
    changed = integrate(*lesson("11_Recent_Topics/paper_digests", title=title), hub())
    for path, text in changed.items():
        assert "<img" not in text, path
        assert "\n## H [" not in text, path
        assert "https://evil.io" not in text, path
        if path.endswith("README.md"):
            assert linked_paths(path, text) - linked_paths(path, hub()[path]) == {
                "11_Recent_Topics/paper_digests/09_new.md"
            }
    row = next(
        line
        for line in changed["11_Recent_Topics/paper_digests/README.md"].splitlines()
        if "09_new.md" in line
    )
    assert row.replace("\\|", "").count("|") == 5


@settings(deadline=None)
@given(st.text(min_size=4, max_size=120))
def test_any_title_adds_exactly_one_link(title: str) -> None:
    """AC-12, AC-15: the added link always resolves to the lesson and nowhere else."""
    placed, draft = lesson("04_Foundations/statistics", title=title)
    for index, text in integrate(placed, draft, hub()).items():
        if index != "CHANGELOG.md":
            new = linked_paths(index, text) - linked_paths(index, hub()[index])
            assert new == {placed.path}


def test_packages_appended_once_in_house_style() -> None:
    """FR-12: missing packages join requirements.txt."""
    packages = ("NumPy==2.1", "uvicorn", "rank-bm25==0.2.2", "pinecone-client>=3", "rank_bm25")
    text = integrate(*lesson(packages=packages), hub())["requirements.txt"]
    assert text == hub()["requirements.txt"] + (
        "\n# Added for lessons\nrank-bm25>=0.2.2\npinecone-client>=3\n"
    )


@pytest.mark.parametrize(
    "package",
    [
        "-r other.txt",
        "--index-url=http://e",
        "x @ https://e/x.whl",
        "git+https://e",
        "a\nb",
        "a\n",
        "x; python_version<'3'",
        "",
        "../pkg",
    ],
)
def test_unsafe_package_stops_the_lesson(package: str) -> None:
    """NFR-2: only a plain PyPI requirement is accepted."""
    with pytest.raises(LessonStoppedError, match="requirement"):
        integrate(*lesson(packages=(package,)), hub())


@pytest.mark.parametrize(
    "missing", ["PROGRESS.md", "CHANGELOG.md", "03_AI_Engineer/README.md", "requirements.txt"]
)
def test_missing_index_file_stops_the_lesson(missing: str) -> None:
    """NFR-3: the missing file is named."""
    files = hub()
    del files[missing]
    with pytest.raises(LessonStoppedError, match=missing):
        integrate(*lesson(packages=("x-lib",)), files)


@pytest.mark.parametrize(
    ("path", "text", "section"),
    [
        ("PROGRESS.md", "## Track 3: AI Engineer\n### Advanced\n", "Intermediate"),
        ("PROGRESS.md", "### Intermediate\n", "Track 3"),
        ("CHANGELOG.md", "# Changelog\n", "version"),
    ],
)
def test_missing_section_stops_the_lesson(path: str, text: str, section: str) -> None:
    """NFR-3: the missing section is named."""
    with pytest.raises(LessonStoppedError, match=section):
        integrate(*lesson(), {**hub(), path: text})


def test_draft_for_another_path_is_refused() -> None:
    """FR-3, AC-5: code decides the path; a draft cannot move it."""
    placed, draft = lesson()
    with pytest.raises(LessonStoppedError, match="path"):
        integrate(placed, draft.model_copy(update={"path": "docs/x.ipynb"}), hub())
    moved = placed.model_copy(update={"path": "docs/x.ipynb"})
    with pytest.raises(LessonStoppedError, match="path"):
        integrate(moved, draft.model_copy(update={"path": "docs/x.ipynb"}), hub())


def test_progress_line_stays_above_closing_checklist_items() -> None:
    """FR-12: a lesson joins the lesson links, not below "Completed ..."."""
    progress = integrate(*lesson(), hub())["PROGRESS.md"]
    assert "09_new.ipynb)\n- [ ] Completed at least 1 intermediate mini-project\n" in progress


def test_tied_link_columns_use_the_leftmost() -> None:
    """FR-12: tables that link from two columns put the lesson in the first."""
    files = hub()
    row = "| 3 | Agents | [Agents](intermediate/04_a.ipynb) | Build |\n"
    tied = "| 4 | Evals | Read | [Evals](intermediate/06_e.ipynb) |\n"
    index = "03_AI_Engineer/README.md"
    files[index] = files[index].replace("| Hybrid search |\n", "| Hybrid search |\n" + tied + row)
    files[index] = files[index].replace(
        "[Advanced RAG](intermediate/01_advanced_rag.ipynb) | Hybrid search |",
        "Read | [RAG](intermediate/01_advanced_rag.ipynb) |",
    )
    files[index] = files[index].replace(row, row + row.replace("04_a", "05_b"))
    readme = integrate(*lesson(), files)[index]
    assert "| — | Query Rewriting | [Query Rewriting](intermediate/09_new.ipynb) | — |" in readme
