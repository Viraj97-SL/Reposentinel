"""Safe notebook and Markdown edits (FR-7, FR-8, AC-8)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import nbformat
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from reposentinel.lessons.models import Cell, CellEdit, LessonStoppedError, SectionEdit
from reposentinel.lessons.notebook_edit import (
    apply_cell_edits,
    apply_section_edits,
    build_notebook,
    markdown_headings,
    read_cells,
)

PATH = "03_AI_Engineer/advanced/09_demo.ipynb"
NEW = Cell(kind="code", source="x = 2\nprint(x)")


def _md(source: str) -> Cell:
    return Cell(kind="markdown", source=source)


def _demo() -> str:
    cells = [_md("# Demo"), _md("Explain."), Cell(kind="code", source="x = 1"), _md("End.")]
    return build_notebook(cells, PATH)


def _raw_cells(text: str) -> list[str]:
    """Each cell's exact text, found independently of the code under test."""
    decoder = json.JSONDecoder()
    index = text.index("[", text.index('"cells"')) + 1
    found: list[str] = []
    while True:
        while text[index] in " \r\n\t,":
            index += 1
        if text[index] == "]":
            return found
        _, end = decoder.raw_decode(text, index)
        found.append(text[index:end])
        index = end


def test_build_notebook_house_style() -> None:
    """FR-7: valid nbformat 4.5 with badge first, ids, kernelspec and no outputs."""
    text = _demo()
    data = json.loads(text)
    nbformat.validate(nbformat.reads(text, as_version=4))
    assert (data["nbformat"], data["nbformat_minor"]) == (4, 5)
    assert data["metadata"]["kernelspec"]["name"] == "python3"
    assert data["metadata"]["language_info"]["version"].startswith("3.11")
    badge = "".join(data["cells"][0]["source"])
    assert f"viraj97-sl/ai-ml-ds-learning-hub/blob/master/{PATH}" in badge
    assert "colab-badge.svg" in badge
    assert len({cell["id"] for cell in data["cells"]}) == len(data["cells"])
    assert data["cells"][3]["outputs"] == [] and data["cells"][3]["execution_count"] is None


def test_build_notebook_does_not_duplicate_badge() -> None:
    """FR-7: a badge supplied by a model is replaced by the house badge."""
    fake = _md('<a href="x"><img src="colab-badge.svg"/></a>')
    assert [c.source for c in read_cells(build_notebook([fake, _md("# T")], PATH))][1:] == ["# T"]


def test_empty_edit_is_identical() -> None:
    """AC-8: no edits, no change."""
    assert apply_cell_edits(_demo(), []) == _demo()


def test_replace_changes_only_that_cell() -> None:
    """AC-8: cells not named are byte-for-byte identical; id is kept."""
    before = _demo()
    after = apply_cell_edits(before, [CellEdit(action="replace", index=3, cells=(NEW,))])
    old, new = _raw_cells(before), _raw_cells(after)
    assert [c for i, c in enumerate(new) if i != 3] == [c for i, c in enumerate(old) if i != 3]
    assert json.loads(new[3])["id"] == json.loads(old[3])["id"]
    assert read_cells(after)[3] == NEW
    nbformat.validate(nbformat.reads(after, as_version=4))


def test_indexes_refer_to_the_original() -> None:
    """AC-8: several edits are all addressed by original index."""
    edits = [
        CellEdit(action="insert_after", index=2, cells=(_md("a"), _md("b"))),
        CellEdit(action="replace", index=4, cells=(_md("new end"),)),
    ]
    sources = [c.source for c in read_cells(apply_cell_edits(_demo(), edits))]
    assert sources[1:] == ["# Demo", "Explain.", "a", "b", "x = 1", "new end"]


@pytest.mark.parametrize(
    "edits",
    [
        [("replace", 0)],
        [("replace", 1)],
        [("replace", 99)],
        [("insert_after", 5)],
        [("replace", 2), ("replace", 2)],
        [("replace", 2), ("insert_after", 2)],
    ],
    ids=["badge", "title", "range", "range-insert", "repeated", "overlap"],
)
def test_bad_cell_targets_stop_the_lesson(edits: list[tuple[Any, int]]) -> None:
    """AC-8: protected, unknown, repeated or overlapping targets are refused."""
    plan = [CellEdit(action=a, index=i, cells=(NEW,)) for a, i in edits]
    with pytest.raises(LessonStoppedError):
        apply_cell_edits(_demo(), plan)


def test_the_overview_can_be_corrected_under_the_same_title() -> None:
    """FR-11: the overview holds the promises, so a revision must be able to change it."""
    fixed = CellEdit(action="replace", index=1, cells=(_md("# Demo\n\nWhat it really does."),))
    sources = [cell.source for cell in read_cells(apply_cell_edits(_demo(), [fixed]))]
    assert sources[1] == "# Demo\n\nWhat it really does." and sources[2] == "Explain."


@pytest.mark.parametrize("cell", [_md("# Other\n\nx"), _md("Demo"), _md("## Demo")])
def test_the_title_itself_stays(cell: Cell) -> None:
    """AC-8."""
    with pytest.raises(LessonStoppedError, match="title"):
        apply_cell_edits(_demo(), [CellEdit(action="replace", index=1, cells=(cell,))])


@pytest.mark.parametrize("bad", ["not json", "[]", '{"cells": 3}', '{"cells": [1]}'])
def test_unreadable_notebook_stops(bad: str) -> None:
    """NFR-3: a broken file is a clear failure."""
    with pytest.raises(LessonStoppedError):
        apply_cell_edits(bad, [CellEdit(action="replace", index=0, cells=(NEW,))])


def test_no_ids_added_to_old_notebooks() -> None:
    """AC-8: a notebook without cell ids keeps that shape."""
    data = json.loads(_demo())
    for cell in data["cells"]:
        del cell["id"]
    text = json.dumps(data, indent=1)
    after = apply_cell_edits(text, [CellEdit(action="insert_after", index=2, cells=(NEW,))])
    assert all("id" not in cell for cell in json.loads(after)["cells"])


_TEXT = st.text(st.characters(blacklist_categories=("Cs",)), max_size=30)


@st.composite
def _notebooks(draw: st.DrawFn) -> str:
    sources = draw(st.lists(_TEXT, min_size=2, max_size=5))
    cells = [
        {"metadata": {"k": draw(_TEXT)}, "id": f"c{i}", "cell_type": "markdown", "source": [s]}
        for i, s in enumerate(sources)
    ]
    body: dict[str, Any] = {"nbformat": 4, "cells": cells, "nbformat_minor": 5, "metadata": {}}
    indent = draw(st.sampled_from([None, 1, 2, "\t"]))
    text = json.dumps(body, indent=indent, ensure_ascii=draw(st.booleans()))
    if draw(st.booleans()):
        text = text.replace("\n", "\r\n")
    return text + draw(st.sampled_from(["", "\n", "\r\n"]))


@settings(max_examples=150, deadline=None)
@given(_notebooks(), st.data())
def test_property_one_cell_edit_is_local(text: str, data: st.DataObject) -> None:
    """AC-8: for any layout, only the named cell changes and the file stays valid JSON."""
    old = _raw_cells(text)
    index = data.draw(st.integers(0, len(old) - 1))
    action = data.draw(st.sampled_from(["replace", "insert_after"]))
    source = data.draw(_TEXT)
    headings = markdown_headings(json.loads(old[index])["source"][0])
    if action == "replace" and any(level == 1 for level, _ in headings):
        return  # a title cell is protected, also one that is only "#"
    after = apply_cell_edits(text, [CellEdit(action=action, index=index, cells=(_md(source),))])
    new = _raw_cells(after)
    json.loads(after)
    keep = old if action == "insert_after" else old[:index] + old[index + 1 :]
    changed = index + 1 if action == "insert_after" else index
    assert new[:changed] + new[changed + 1 :] == keep
    assert after.startswith(text[: text.index(old[0])])
    assert after.endswith(text[text.rindex(old[-1]) + len(old[-1]) :])
    assert after.count("\r\n") == 0 or "\r\n" in text


PAGE = """# Title

Intro.

## Setup
Old setup.

```bash
## not a heading
```

### Detail
Deep.

## Usage
Use it."""


def test_section_edits_leave_the_rest_identical() -> None:
    """AC-8: only the named section changes; fenced '##' is not a heading."""
    edit = SectionEdit(action="replace", heading="## Setup", markdown="## Setup\nNew.")
    after = apply_section_edits(PAGE, [edit])
    assert (
        after
        == PAGE[: PAGE.index("## Setup")] + "## Setup\nNew.\n\n" + PAGE[PAGE.index("## Usage") :]
    )


def test_section_insert_keeps_crlf_and_no_final_newline() -> None:
    """AC-8: line endings and the missing final newline survive."""
    page = PAGE.replace("\n", "\r\n")
    edit = SectionEdit(action="insert_after", heading="## Usage", markdown="## More\ntext")
    after = apply_section_edits(page, [edit])
    assert after == page + "\r\n\r\n## More\r\ntext"


def test_section_insert_in_the_middle() -> None:
    """AC-8: an inserted section is separated by blank lines."""
    edit = SectionEdit(action="insert_after", heading="## Setup", markdown="## New\nn")
    after = apply_section_edits(PAGE, [edit])
    assert "Deep.\n\n## New\nn\n\n## Usage" in after
    assert apply_section_edits(PAGE, []) == PAGE


@pytest.mark.parametrize(
    "edits",
    [
        [("replace", "## Missing", "x")],
        [("replace", "## not a heading", "x")],
        [("replace", "# Title", "x")],
        [("replace", "## Setup", "x"), ("replace", "### Detail", "y")],
        [("replace", "## Setup", "x"), ("insert_after", "## Setup", "y")],
        [("replace", "## Setup", "```python\nnever closed")],
    ],
    ids=["unknown", "fenced", "title", "overlap", "repeated", "open-fence"],
)
def test_bad_section_targets_stop_the_lesson(edits: list[tuple[Any, str, str]]) -> None:
    """AC-8: unknown, protected, overlapping or file-breaking edits are refused."""
    plan = [SectionEdit(action=a, heading=h, markdown=m) for a, h, m in edits]
    with pytest.raises(LessonStoppedError):
        apply_section_edits(PAGE, plan)


def test_duplicate_heading_is_ambiguous() -> None:
    """AC-8: a heading that appears twice cannot be addressed."""
    page = "---\n# comment\n---\n# T\n## A\n1\n## A\n2\n"
    with pytest.raises(LessonStoppedError, match="more than once"):
        apply_section_edits(page, [SectionEdit(action="replace", heading="## A", markdown="x")])


@pytest.mark.skipif("LEARNING_HUB_PATH" not in os.environ, reason="needs a local clone")
def test_real_notebooks_round_trip() -> None:
    """AC-8: on every real notebook, edits touch nothing they do not name."""
    files = sorted(Path(os.environ["LEARNING_HUB_PATH"]).rglob("*.ipynb"))
    assert files
    for file in files:
        text = file.read_bytes().decode("utf-8")
        assert apply_cell_edits(text, []) == text, file
        old = _raw_cells(text)
        last = len(old) - 1
        after = apply_cell_edits(text, [CellEdit(action="replace", index=last, cells=(NEW,))])
        new = _raw_cells(after)
        assert new[:-1] == old[:-1] and len(new) == len(old), file
        assert after.replace(new[-1], old[-1]) == text, file
