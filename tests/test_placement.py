"""Placement rules: code, not the model, decides where a lesson goes (FR-3 to FR-5)."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from reposentinel.curriculum.homes import load_curriculum
from reposentinel.curriculum.models import (
    LessonFormat,
    LessonRecord,
    Operation,
    PlacementError,
    RepoMap,
    WorkOrder,
)
from reposentinel.curriculum.placement import is_approved_path, place

CURRICULUM = load_curriculum()
ADVANCED = "03_AI_Engineer/advanced"
INTERMEDIATE = "03_AI_Engineer/intermediate"
DIGESTS = "11_Recent_Topics/paper_digests"
RAG = f"{INTERMEDIATE}/01_advanced_rag.ipynb"


def lesson(path: str, title: str, *headings: str) -> LessonRecord:
    fmt = LessonFormat.NOTEBOOK if path.endswith(".ipynb") else LessonFormat.MARKDOWN
    return LessonRecord(path=path, title=title, headings=headings, format=fmt)


def repo(*lessons: LessonRecord, files: tuple[str, ...] = ()) -> RepoMap:
    paths = frozenset([*(item.path for item in lessons), *files])
    return RepoMap(commit_sha="abc", lessons=lessons, files=paths)


def order(title: str = "Quantum Kernel Methods", **fields: Any) -> WorkOrder:
    base: dict[str, Any] = {
        "operation": Operation.CREATE,
        "home": ADVANCED,
        "title": title,
        "objectives": ("Explain it", "Build it"),
        "closest_lessons": (RAG,),
        "rationale": "Not covered.",
        "search_queries": ("query",),
    }
    return WorkOrder(**{**base, **fields})


RAG_LESSON = lesson(RAG, "Advanced RAG Techniques", "1. Hybrid Search", "Exercises")


def test_create_gets_next_number_and_slug():
    """AC-3: the folder ends at 08, so the new file starts with 09_."""
    files = tuple(f"{ADVANCED}/0{n}_x.ipynb" for n in range(1, 9))
    placed = place(order(), repo(RAG_LESSON, files=files), CURRICULUM)
    assert placed.path == f"{ADVANCED}/09_quantum_kernel_methods.ipynb"
    assert placed.format is LessonFormat.NOTEBOOK
    assert placed.home.path == ADVANCED and placed.note is None


def test_numbering_uses_highest_number_despite_duplicates_and_gaps():
    """FR-3: two 05_ files and a gap still give highest plus one."""
    files = (f"{ADVANCED}/05_a.ipynb", f"{ADVANCED}/05_b.ipynb", f"{ADVANCED}/11_c.md")
    placed = place(order(), repo(RAG_LESSON, files=files), CURRICULUM)
    assert placed.path.startswith(f"{ADVANCED}/12_")


def test_empty_folder_starts_at_one_and_full_folder_stops():
    """FR-3: numbers stay two digits."""
    assert place(order(), repo(RAG_LESSON), CURRICULUM).path.startswith(f"{ADVANCED}/01_")
    with pytest.raises(PlacementError, match="number"):
        place(order(), repo(RAG_LESSON, files=(f"{ADVANCED}/99_a.ipynb",)), CURRICULUM)


def test_model_target_path_is_ignored_on_create():
    """FR-3, AC-5: the model never chooses the path."""
    placed = place(order(target_path=".github/workflows/x.yml"), repo(RAG_LESSON), CURRICULUM)
    assert placed.path.startswith(f"{ADVANCED}/01_")
    assert placed.order.target_path is None


def test_long_titles_are_capped():
    """FR-3: house naming keeps file names short."""
    placed = place(order("Zeta " * 24), repo(RAG_LESSON), CURRICULUM)
    name = placed.path.rpartition("/")[2]
    assert len(name) <= len("01_") + 60 + len(".ipynb")
    assert not name.removesuffix(".ipynb").endswith("_")


def test_unnumbered_markdown_home():
    """FR-3: paper digests are Markdown without numbers."""
    placed = place(order("State Space Models", home=DIGESTS), repo(RAG_LESSON), CURRICULUM)
    assert placed.path == f"{DIGESTS}/state_space_models.md"


def test_never_overwrites_an_existing_file():
    """FR-3: an existing file of the same name stops the order."""
    existing = f"{DIGESTS}/State_Space_Models.md"
    with pytest.raises(PlacementError, match="exists"):
        place(
            order("State Space Models", home=DIGESTS),
            repo(RAG_LESSON, files=(existing,)),
            CURRICULUM,
        )


@pytest.mark.parametrize(
    "home",
    [
        None,
        "docs/ml",
        ".github/workflows",
        "12_New",
        f"{ADVANCED}/",
        "03_AI_Engineer",
        f"{ADVANCED}/sub",
        f"{ADVANCED}/..",
    ],
)
def test_create_needs_exactly_an_approved_home(home):
    """FR-5, AC-5."""
    with pytest.raises(PlacementError, match="approved home"):
        place(order(home=home), repo(RAG_LESSON), CURRICULUM)


@pytest.mark.parametrize(
    "title", ["！！！！！", "Advanced Guide", "Good\nTitle here", "Bad\u202etitle"]
)
def test_unusable_titles_are_rejected(title):
    """FR-3, NFR-2: no slug, no subject or hidden characters."""
    with pytest.raises(PlacementError, match="title"):
        place(order(title), repo(RAG_LESSON), CURRICULUM)


def test_invented_closest_lesson_is_rejected():
    """AC-2."""
    with pytest.raises(PlacementError, match="closest"):
        place(order(closest_lessons=(f"{ADVANCED}/42_no.ipynb",)), repo(RAG_LESSON), CURRICULUM)


def test_deepen_an_existing_lesson():
    """FR-3."""
    asked = order(operation=Operation.DEEPEN, target_path=RAG, home="docs")
    placed = place(asked, repo(RAG_LESSON), CURRICULUM)
    assert placed.path == RAG and placed.home.path == INTERMEDIATE
    assert placed.order.home == INTERMEDIATE


@pytest.mark.parametrize(
    "target",
    [
        None,
        f"{ADVANCED}/99_missing.ipynb",
        "05_Hands_On_Labs/mini_projects/a.md",
        "docs/a.md",
        "04_Foundations/mathematics/notes.md",
    ],
)
def test_deepen_needs_an_existing_lesson_in_a_home(target):
    """AC-2, FR-5: missing, outside a home or wrong format for the home."""
    others = [
        lesson(path, "Other")
        for path in (
            "05_Hands_On_Labs/mini_projects/a.md",
            "docs/a.md",
            "04_Foundations/mathematics/notes.md",
        )
    ]
    with pytest.raises(PlacementError):
        place(
            order(operation=Operation.DEEPEN, target_path=target),
            repo(RAG_LESSON, *others),
            CURRICULUM,
        )


def test_advanced_rag_becomes_deepen():
    """AC-4: and the home the model proposed does not matter."""
    basic = lesson("03_AI_Engineer/beginner/04_basic_rag.ipynb", "Basic RAG")
    asked = order("Advanced RAG", home="03_AI_Engineer/beginner")
    placed = place(asked, repo(basic, RAG_LESSON), CURRICULUM)
    assert placed.path == RAG
    assert placed.order.operation is Operation.DEEPEN
    assert placed.order.target_path == RAG
    assert placed.note is not None and RAG in placed.note


@pytest.mark.parametrize(
    "title",
    ["Introduction to Retrieval-Augmented Generation", "A Complete Guide to RAG Techniques"],
)
def test_abbreviations_and_generic_words_do_not_hide_a_duplicate(title):
    """FR-4."""
    assert place(order(title), repo(RAG_LESSON), CURRICULUM).path == RAG


@pytest.mark.parametrize(
    "existing, proposed",
    [
        ("Model Quantization", "Quantising Models"),
        ("Inference Optimization", "Optimising Inference"),
        ("Evaluating RAG", "RAG Evaluation Explained"),
        ("Deploying Models", "Model Deployment"),
        ("PCA", "Principal Component Analysis"),
    ],
)
def test_word_forms_and_spellings_do_not_hide_a_duplicate(existing, proposed):
    """FR-4: British and American spellings, verb forms and filler words."""
    path = f"{ADVANCED}/01_lesson.ipynb"
    asked = order(proposed, closest_lessons=(path,))
    assert place(asked, repo(lesson(path, existing)), CURRICULUM).path == path


def test_new_subtopic_is_allowed_when_not_covered():
    """FR-4: a specific subtopic of an existing lesson is new."""
    placed = place(order("Reranking with cross-encoders"), repo(RAG_LESSON), CURRICULUM)
    assert placed.order.operation is Operation.CREATE


def test_new_subtopic_is_deepen_when_a_heading_covers_it():
    """FR-4: a section on exactly this subject counts as covered."""
    covered = lesson(RAG, "Advanced RAG Techniques", "2. Cross-Encoder Reranking")
    assert place(order("Reranking with cross-encoders"), repo(covered), CURRICULUM).path == RAG


def test_words_spread_over_title_and_headings_are_covered():
    """FR-4: a list of the lesson's own sections is not a new lesson."""
    path = "01_Data_Scientist/intermediate/05_ensemble_methods.ipynb"
    ensemble = lesson(path, "Ensemble Methods", "1. Bagging", "2. Boosting", "3. Stacking")
    asked = order("Ensemble Learning: Bagging, Boosting and Stacking", closest_lessons=(path,))
    assert place(asked, repo(ensemble), CURRICULUM).path == path


@pytest.mark.parametrize(
    "path",
    ["05_Hands_On_Labs/mini_projects/ds_01_titanic.md", "docs/specialised/titanic.md"],
)
def test_duplicate_outside_the_homes_is_rejected(path):
    """FR-4: the best match cannot be edited, so nothing is written."""
    repo_map = repo(RAG_LESSON, lesson(path, "Titanic Survival Analysis"))
    with pytest.raises(PlacementError, match="outside"):
        place(order("Titanic Survival Analysis"), repo_map, CURRICULUM)


def test_index_pages_are_not_lessons_for_the_duplicate_check():
    """FR-4: a README that lists a topic does not teach it."""
    readme = lesson(f"{ADVANCED}/README.md", "Quantum Kernel Methods")
    placed = place(order(), repo(RAG_LESSON, readme), CURRICULUM)
    assert placed.order.operation is Operation.CREATE


@pytest.mark.parametrize(
    "open_path",
    [f"{ADVANCED}/01_quantum_kernel_methods.ipynb", f"{ADVANCED}/07_quantum_kernel_methods.ipynb"],
)
def test_create_already_in_an_open_pr_is_rejected(open_path):
    """Spec section 9: no second pull request for the same target."""
    with pytest.raises(PlacementError, match="open pull request"):
        place(order(), repo(RAG_LESSON), CURRICULUM, frozenset({open_path}))


def test_deepen_already_in_an_open_pr_is_rejected():
    """Spec section 9."""
    with pytest.raises(PlacementError, match="open pull request"):
        place(order("Advanced RAG"), repo(RAG_LESSON), CURRICULUM, frozenset({RAG}))


@pytest.mark.parametrize(
    "path",
    [
        "",
        "docs/a.md",
        ".github/workflows/x.ipynb",
        f"{ADVANCED}/.hidden.ipynb",
        f"{ADVANCED}/../09_a.ipynb",
        f"{ADVANCED}\\09_a.ipynb",
        f"/{ADVANCED}/09_a.ipynb",
        f"{ADVANCED}/09_a.ipynb\n",
        f"{ADVANCED}/09\u200b_a.ipynb",
        f"{ADVANCED}/09_a b.ipynb",
        f"{ADVANCED}/09_a.md",
        f"{ADVANCED}/09_a.IPYNB",
        f"{ADVANCED}/README.md",
        f"{DIGESTS}/README.md",
        f"{DIGESTS}/a.ipynb",
        "13_Extra/01_a.ipynb",
        "01_a.ipynb",
        f"{ADVANCED}/{'a' * 200}.ipynb",
    ],
)
def test_unsafe_paths_are_not_approved(path):
    """FR-5, AC-5."""
    assert not is_approved_path(path, CURRICULUM)


@given(st.text(max_size=80) | st.lists(st.sampled_from(
    ["docs", "..", ".github", "", ADVANCED, DIGESTS, "a.ipynb", "b.md", "\\", "\x00"]
), max_size=4).map("/".join))  # fmt: skip
def test_approved_paths_are_always_inside_a_home(path):
    """AC-5: whatever the input, an approved path is safe."""
    if is_approved_path(path, CURRICULUM):
        home = CURRICULUM.home_for(path)
        assert home is not None and not path.startswith(("docs", ".", "/"))
        assert "\\" not in path and path.isprintable()
        assert not any(part.startswith(".") for part in path.split("/"))


@given(st.text(min_size=4, max_size=120), st.sampled_from([h.path for h in CURRICULUM.homes]))
def test_any_title_gives_an_approved_path_or_an_error(title, home):
    """FR-3, AC-5: place() never returns an unapproved path."""
    try:
        placed = place(order(title, home=home), repo(RAG_LESSON), CURRICULUM)
    except PlacementError:
        return
    assert is_approved_path(placed.path, CURRICULUM)
