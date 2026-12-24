"""An edit keeps the layout of code it was not asked to change (SPEC-005, FR-9)."""

from __future__ import annotations

import ast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from reposentinel.lessons.code_layout import keep_layout

LIST = """splitters = [
    ('Recursive', 'General text'),  # default
    ('Token', 'LLM context-aware'),
]"""
FLAT = "splitters = [    ('Recursive', 'General text'),    ('Token', 'LLM context-aware'),]"
PLAIN = LIST.replace("  # default", "")


def test_a_flattened_list_gets_its_lines_back() -> None:
    """SPEC-005 FR-9: seen in the repair of pull request 37."""
    old, new = f"import a\n{PLAIN}\nprint(1)", f"import b\n{FLAT}\nprint(1)"
    assert keep_layout(old, new) == f"import b\n{PLAIN}\nprint(1)"


def test_a_flattened_list_inside_changed_code_gets_its_lines_back() -> None:
    """SPEC-005 FR-9."""
    old = "def f():\n    x = [\n        1,\n        2,\n    ]\n    return old(x)"
    new = "def f():\n    x = [1, 2]\n    return new(x)"
    assert keep_layout(old, new) == old.replace("old", "new")


@pytest.mark.parametrize(
    "old, new",
    [
        (PLAIN, FLAT.replace("Token", "HTML")),  # The content changed.
        (LIST, FLAT),  # A comment was removed, which may have been the point.
        (FLAT, PLAIN),  # Spreading code out is an improvement.
        (PLAIN, f"{FLAT}; y = 1"),
        (PLAIN, "not python ("),
        ("not python (", FLAT),
        ("%%bash\nls", FLAT),
        ("%pip install \\\n  a", "%pip install b"),
        (PLAIN, f"if x: {FLAT}"),
    ],
)
def test_anything_else_is_left_as_the_model_wrote_it(old: str, new: str) -> None:
    """SPEC-005 FR-9."""
    assert keep_layout(old, new) == new


def test_magic_lines_do_not_stop_the_check() -> None:
    """SPEC-005 FR-9."""
    old, new = f"%pip install a\n{PLAIN}", f"%pip install b\n{FLAT}"
    assert keep_layout(old, new) == f"%pip install b\n{PLAIN}"


def test_an_elif_is_not_taken_for_an_if() -> None:
    """SPEC-005 FR-9: they parse to the same node, so a swap would change or break the code."""
    first, second = "if x > 0:\n    a()\n", "if x == 5:\n    b(\n        1\n    )"
    flat = "if x == 5:\n    b(1)"
    fixed = keep_layout(f"{first}{second}", f"{first}el{flat}")
    assert f"\nel{second}" in fixed
    apart = keep_layout(f"{first}el{second}", f"{first}z = 1\n{flat}")
    assert f"z = 1\n{second}" in apart


def test_a_statement_written_twice_keeps_its_short_form() -> None:
    """SPEC-005 FR-9: it is not known which of the two the model copied."""
    old = "a = f(\n    1\n)\nb = 2\na = f(1)"
    assert keep_layout(old, old) == old


@settings(max_examples=100, deadline=None)
@given(
    st.lists(
        st.sampled_from(
            [
                PLAIN,
                FLAT,
                "x = 1",
                "if x:\n    y(\n        1\n    )",
                "if x:\n    y(1)\nelif z:\n    y(1)",
                "if z:\n    y(\n        1)",
                "# note",
            ]
        ),
        min_size=2,
        max_size=8,
    )
)
def test_property_the_meaning_never_changes(parts: list[str]) -> None:
    """SPEC-005 FR-9."""
    half = len(parts) // 2
    old, new = "\n".join(parts[:half]), "\n".join(parts[half:])
    kept = keep_layout(old, new)
    assert ast.dump(ast.parse(kept)) == ast.dump(ast.parse(new))
