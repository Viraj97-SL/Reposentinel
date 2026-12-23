"""Load and validate the approved lesson folders."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

from reposentinel.curriculum.models import Curriculum

_CONFIG = Path(__file__).parent.parent / "config" / "curriculum.yaml"


@lru_cache(maxsize=1)
def load_curriculum(path: Path = _CONFIG) -> Curriculum:
    """Read ``curriculum.yaml``. Raises on any unknown or missing field."""
    return Curriculum.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
