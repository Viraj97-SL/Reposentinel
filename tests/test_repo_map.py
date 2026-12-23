"""Repo map (FR-1, AC-1)."""

from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from reposentinel.curriculum.homes import load_curriculum
from reposentinel.curriculum.models import LessonFormat, Level, RepoMap
from reposentinel.curriculum.repo_map import build_repo_map, linked_paths, render_repo_map

NB = "03_AI_Engineer/intermediate/01_advanced_rag.ipynb"


def notebook(*cells: tuple[str, str]) -> str:
    return json.dumps({"cells": [{"cell_type": k, "source": s.splitlines(True)} for k, s in cells]})


def build(files: dict[str, str | None]) -> RepoMap:
    return build_repo_map(files, "abc123", load_curriculum())


def test_only_numbered_folder_lessons_appear_once() -> None:
    """AC-1: every lesson appears once; READMEs, docs/ and other files do not."""
    files: dict[str, str | None] = {
        NB: notebook(("markdown", "# Advanced RAG")),
        "00_Overview/how_to_use.md": "# How to use",
        "11_Recent_Topics/README.md": "# Recent",
        "docs/x.md": "# X",
        "12_Other/y.md": "# Y",
        "README.md": "# Hub",
        "03_AI_Engineer/.hidden/z.md": "# Z",
        "10_Hackathons/starter.py": "",
    }
    result = build(files)
    assert [lesson.path for lesson in result.lessons] == ["00_Overview/how_to_use.md", NB]
    assert result.files == frozenset(files)
    assert result.commit_sha == "abc123"


def test_notebook_title_skips_badge_and_code() -> None:
    """FR-1: title is the first real H1, not a badge or a comment in code."""
    text = notebook(
        ("markdown", "[![Open In Colab](https://colab.research.google.com/badge.svg)](x)"),
        ("code", "# not a title"),
        ("markdown", "```python\n# nor this\n```\n# **Advanced** `RAG`\n## One\n### Two\n#### No"),
    )
    lesson = build({NB: text}).lessons[0]
    assert lesson.title == "Advanced RAG"
    assert lesson.headings == ("One", "Two")
    assert (lesson.level, lesson.number) == (Level.INTERMEDIATE, 1)
    assert lesson.format is LessonFormat.NOTEBOOK


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        "[]",
        '{"cells": 3}',
        '{"cells": [1]}',
        '{"cells": [{"source": 5}]}',
        None,
        "[" * 100_000,
    ],
)
def test_broken_or_unloaded_notebook_uses_filename(text: str | None) -> None:
    """FR-1: one bad notebook must not stop the map."""
    lesson = build({NB: text}).lessons[0]
    assert lesson.title == "Advanced rag"
    assert lesson.headings == ()


def test_headings_are_capped() -> None:
    """FR-1: at most 25 headings of at most 120 characters."""
    body = "# T\n" + "".join(f"## {'h' * 200}{i}\n" for i in range(40))
    lesson = build({"07_Resources/books.md": body}).lessons[0]
    assert len(lesson.headings) == 25
    assert all(len(h) == 120 for h in lesson.headings)
    assert lesson.number is None
    assert lesson.level is Level.ALL


def test_linked_from_resolves_relative_encoded_and_anchored_links() -> None:
    """FR-1: inbound index links of every lesson."""
    target = "03_AI_Engineer/explainability_(shap,_lime).md"
    files: dict[str, str | None] = {
        target: "# Explain",
        "README.md": "[a](03_AI_Engineer/explainability_%28shap,_lime%29.md#top)",
        "03_AI_Engineer/README.md": '<a href="./explainability_(shap,_lime).md">b</a>',
        "01_Data_Scientist/README.md": "[c](../03_AI_Engineer/explainability_(shap,_lime).md)",
        "PROGRESS.md": "`[no](03_AI_Engineer/explainability_(shap,_lime).md)`",
        ".mkdocs/mkdocs.yml": f"nav:\n  - E: {target}\nextra:\n  x: other.md\n",
    }
    lesson = build(files).lessons[0]
    assert lesson.linked_from == (
        ".mkdocs/mkdocs.yml",
        "01_Data_Scientist/README.md",
        "03_AI_Engineer/README.md",
        "README.md",
    )


def test_external_and_escaping_links_are_ignored() -> None:
    """FR-1: links that leave the repository are not lesson links."""
    text = "[a](https://x.io/a.md) [b](//x.io/b.md) [c](../../c.md) [d](#anchor) [e](/07_R/e.md)"
    assert linked_paths("README.md", text) == {"07_R/e.md"}


def _many() -> RepoMap:
    return build(
        {
            f"07_Resources/{i:02d}_topic.md": f"# Topic {i} <x>\n## Alpha\n## Beta\n## Gamma\n"
            for i in range(20)
        }
    )


def test_render_shows_everything_when_it_fits() -> None:
    """FR-1/FR-2: compact text grouped by folder."""
    text = render_repo_map(_many(), 10_000)
    assert text.startswith("## 07_Resources\n- 00_topic.md: Topic 0")
    assert "Alpha; Beta; Gamma" in text
    assert "<x>" not in text


def test_render_drops_headings_before_lessons() -> None:
    """FR-1: headings go first when over the limit."""
    text = render_repo_map(_many(), 700)
    assert len(text) <= 700
    assert "Alpha" not in text
    assert all(f"{i:02d}_topic.md" in text for i in range(20))


def test_render_reports_dropped_lessons() -> None:
    """FR-1: a lesson is never dropped silently."""
    text = render_repo_map(_many(), 200)
    assert len(text) <= 200
    assert f"{20 - text.count('_topic.md')} lessons not shown" in text


def test_render_rejects_a_limit_too_small_to_report() -> None:
    """NFR-3: fail loudly instead of returning a silently empty map."""
    with pytest.raises(ValueError, match="max_chars"):
        render_repo_map(_many(), 10)


@given(st.text())
def test_any_markdown_gives_a_title(body: str) -> None:
    """AC-1: every lesson has a non-empty title, whatever its content."""
    lesson = build({"07_Resources/a_b.md": body}).lessons[0]
    assert lesson.title.strip()
    assert "\n" not in lesson.title
