"""Curriculum map and shared models."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from reposentinel.curriculum.homes import load_curriculum
from reposentinel.curriculum.models import LessonFormat, WorkOrder


def test_homes_exclude_docs_and_hidden_folders():
    """FR-5: the old docs tree is never an approved home."""
    paths = [home.path for home in load_curriculum().homes]
    assert len(paths) == len(set(paths))
    assert not [p for p in paths if p.startswith(("docs", ".", "/"))]


def test_home_for_matches_only_the_direct_folder():
    curriculum = load_curriculum()
    home = curriculum.home_for("03_AI_Engineer/advanced/01_x.ipynb")
    assert home is not None and home.format is LessonFormat.NOTEBOOK
    assert curriculum.home_for("03_AI_Engineer/advanced/deep/01_x.ipynb") is None
    assert curriculum.home_for("README.md") is None


def test_work_order_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        WorkOrder.model_validate({"operation": "create", "path": ".github/workflows/x.yml"})
