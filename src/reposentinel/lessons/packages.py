"""Which PyPI projects a notebook needs. A wrong name here would reach readers."""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator

from reposentinel.lessons.notebook_edit import read_cells, split_magics

# Import name to project name, where they differ. The runner's own map
# (target_repo/.github/scripts/run_lessons.py) must agree; a test checks it.
DISTRIBUTIONS = {
    "sklearn": "scikit-learn", "PIL": "pillow", "cv2": "opencv-python-headless", "yaml": "pyyaml",
    "bs4": "beautifulsoup4", "dotenv": "python-dotenv", "faiss": "faiss-cpu", "fitz": "pymupdf",
    "umap": "umap-learn", "skimage": "scikit-image", "psycopg2": "psycopg2-binary",
    "rouge_score": "rouge-score", "google.genai": "google-genai",
    "google.generativeai": "google-generativeai",
}  # fmt: skip
# Part of Colab itself, or a namespace that is not one installable project.
_NOT_PROJECTS = {"google.colab", "google.cloud", "google"}
_PIP_RE = re.compile(r"^\s*[!%]pip\s+install\s+([^#\n]*)", re.MULTILINE)
_NAME_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
# pip options that take the next word as their value.
_WITH_VALUE = {"-r", "--requirement", "-c", "--constraint", "-e", "--editable", "-i", "--index-url"}


def _pip_names(source: str) -> Iterator[str]:
    for match in _PIP_RE.finditer(source):
        words = iter(word.strip("\"'") for word in match.group(1).split())
        for word in words:
            if word in _WITH_VALUE:
                next(words, None)
            elif not word.startswith("-"):
                name = re.split(r"[\[<>=!~]", word)[0]
                if _NAME_RE.fullmatch(name):
                    yield name


def _imported_modules(python: str) -> Iterator[str]:
    try:
        tree = ast.parse(python)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (item.name for item in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            if node.module == "google":
                # "from google import genai" names the package in the alias.
                yield from (f"google.{item.name}" for item in node.names)
            else:
                yield node.module


def _project(module: str) -> str | None:
    top = module.split(".")[0]
    if top in sys.stdlib_module_names:
        return None
    name = ".".join(module.split(".")[:2]) if top == "google" else top
    if name in _NOT_PROJECTS:
        return None
    return DISTRIBUTIONS.get(name, name.replace("_", "-").replace(".", "-"))


def required_packages(content: str) -> tuple[str, ...]:
    """PyPI projects the notebook's code imports or installs, sorted."""
    found: set[str] = set()
    for cell in read_cells(content):
        if cell.kind == "code":
            found.update(_pip_names(cell.source))
            modules = _imported_modules(split_magics(cell.source)[0])
            found.update(name for module in modules if (name := _project(module)))
    return tuple(sorted(found, key=str.lower))
