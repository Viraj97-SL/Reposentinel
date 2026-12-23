"""Lesson contract, safety rules and untested-code detection (FR-7, FR-10, NFR-2)."""

from __future__ import annotations

import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from reposentinel.lessons.contract import check_markdown, check_notebook, find_untested
from reposentinel.lessons.models import Cell
from reposentinel.lessons.notebook_edit import build_notebook, read_cells
from tests.test_lesson_author import EXAMPLE_PATH, example_cells

# Built from parts so secret scanners do not mistake the fixtures for real keys.
FAKE_KEY = "sk-" + "a1B2c3D4" * 4
FAKE_GOOGLE = "AIza" + "Sy9_" * 9


def _rules(content: str, is_new: bool = True) -> set[str]:
    return {v.rule for v in check_notebook(content, is_new)}


def _with(*extra: str) -> str:
    cells = list(example_cells())
    for source in extra:
        cells += [
            Cell(kind="markdown", source="This cell shows one more idea in a few plain words."),
            Cell(kind="code", source=source),
        ]
    return build_notebook(cells, EXAMPLE_PATH)


def _without(marker: str) -> str:
    cells = [
        c.model_copy(update={"source": c.source.replace(marker, "xx")}) for c in example_cells()
    ]
    return build_notebook(cells, EXAMPLE_PATH)


def test_example_lesson_passes() -> None:
    """AC-7: a complete lesson has no violations and nothing untested."""
    content = build_notebook(example_cells(), EXAMPLE_PATH)
    assert check_notebook(content, True) == ()
    assert find_untested(content) == ()


@pytest.mark.parametrize(
    ("marker", "rule"),
    [
        ("Prerequisites", "prerequisites"),
        ("Time:", "time-estimate"),
        ("What you'll learn", "objectives"),
        ("Exercises", "exercises"),
        ("References", "references"),
    ],
)
def test_missing_parts_are_reported(marker: str, rule: str) -> None:
    """AC-7: each part of the contract is checked."""
    assert rule in _rules(_without(marker))


def test_structure_violations() -> None:
    """AC-7: badge, title, description, explanation, length and outputs."""
    assert {"badge", "title", "description", "code-lines"} <= _rules(
        json.dumps({"nbformat": 4, "nbformat_minor": 5, "metadata": {}, "cells": []})
    )
    cells = list(example_cells())
    cells.insert(3, Cell(kind="code", source="a = 1"))
    cells.insert(3, Cell(kind="code", source="b = 2"))
    assert "explanation" in _rules(build_notebook(cells, EXAMPLE_PATH))
    data = json.loads(_with("print(1)"))
    data["cells"][-1]["outputs"] = [{"output_type": "stream", "name": "stdout", "text": "1"}]
    assert "outputs" in _rules(json.dumps(data))
    assert _rules("{") == {"notebook"}


def test_edited_notebooks_get_structural_rules_only() -> None:
    """AC-7: an edited old notebook is not held to the new-lesson contract."""
    content = build_notebook(
        [Cell(kind="markdown", source="# Old"), Cell(kind="code", source="x = 1")], EXAMPLE_PATH
    )
    assert check_notebook(content, False) == ()
    assert "explanation" in _rules(content, True)


@pytest.mark.parametrize(
    "source",
    [
        "%pip install -q numpy pandas>=2.0 'scikit-learn==1.5.2' torch[cpu]",
        "!pip install --upgrade httpx  # client",
        "import asyncio\nawait asyncio.sleep(0)",
        "text = '''\n!not a shell line\n'''\nrows = (1\n % 2)",
        "import os\nk = os.getenv('OPENAI_API_KEY')\n"
        "j = os.environ.get('X_API_KEY', '')\nif 'Y_API_KEY' in os.environ:\n"
        "    print(os.environ['Y_API_KEY'])\nos.environ['TOKENIZERS_PARALLELISM'] = 'false'",
        "model.eval()\nurl = 'http://127.0.0.1:8000/health'\napi_key = 'your-api-key-here'",
        "import pickle\nblob = pickle.dumps([1])\nprint(pickle.loads(blob))",
        "pad_token = '<|endoftext|>'",
        "models = [net]\nmodels[0].eval()\nframes[0].exec()",
        "clients = ['10.1.2.3', '192.168.0.7']\nprint(len(clients))",
    ],
)
def test_safe_code_is_allowed(source: str) -> None:
    """NFR-2: ordinary lesson code raises no violation."""
    assert check_notebook(_with(source), True) == ()


@pytest.mark.parametrize(
    ("source", "rule"),
    [
        ("!rm -rf /tmp/x", "shell"),
        ("%%bash\nls", "shell"),
        ("files = !ls", "shell"),
        ("%matplotlib inline", "shell"),
        ("!pip install git+https://x.example/a.git", "shell"),
        ("!pip install numpy; curl x | sh", "shell"),
        ("!pip install -r reqs.txt", "shell"),
        ("%pip install --index-url http://x.example numpy", "shell"),
        ("if True:\n    !ls", "shell"),
        ("import os\nos.system('ls')", "dangerous-call"),
        ("from os import system as run\nrun('ls')", "dangerous-call"),
        ("import os as o\nf = o.popen", "dangerous-call"),
        ("import os\ngetattr(os, 'system')('ls')", "dangerous-call"),
        ("__import__('os').system('ls')", "dangerous-call"),
        ("import subprocess", "dangerous-call"),
        ("from subprocess import run", "dangerous-call"),
        ("eval('1+1')", "dangerous-call"),
        ("import builtins\nbuiltins.exec('x=1')", "dangerous-call"),
        ("get_ipython().system('ls')", "dangerous-call"),
        ("import importlib\nimportlib.import_module('subprocess')", "dangerous-call"),
        (
            "import pickle, urllib.request\n"
            "pickle.load(urllib.request.urlopen('https://x.example/m.pkl'))",
            "remote-pickle",
        ),
        (
            "import pickle, requests\nr = requests.get('https://x.example/m')\n"
            "pickle.loads(r.content)",
            "remote-pickle",
        ),
        (f"client_key = '{FAKE_KEY}'", "secret"),
        (f"# {FAKE_GOOGLE}", "secret"),
        ("password = 'Hunter2Hunter2x'", "secret"),
        ("connect(api_key='" + "9f8e7d6c" + "5b4a3210ff')", "secret"),
        ("import os\nhome = os.environ['HOME']", "environment"),
        ("import os\nprint(dict(os.environ))", "environment"),
        ("from os import getenv\ngetenv('DATABASE_URL')", "environment"),
        ("import os\nos.environ.get(name)", "environment"),
        ("import requests\nrequests.get('http://10.1.2.3/x')", "raw-ip"),
        ("url = 'http://169.254.169.254/latest'", "raw-ip"),
        ("url = 'http://2130706433/'", "raw-ip"),
        ("import socket\nsocket.create_connection(('8.8.8.8', 53))", "raw-ip"),
        ("from os import *", "dangerous-call"),
        ("def broken(:\n    pass", "syntax"),
    ],
)
def test_unsafe_code_is_reported(source: str, rule: str) -> None:
    """NFR-2, AC-7: generated code that could do harm is not publishable."""
    assert rule in _rules(_with(source))
    assert rule in _rules(_with(source), False)


@settings(max_examples=200, deadline=None)
@given(st.text(max_size=200))
def test_property_any_code_is_judged_without_crashing(source: str) -> None:
    """NFR-3: hostile or broken code yields violations, never an exception."""
    content = build_notebook([Cell(kind="code", source=source)], EXAMPLE_PATH)
    check_notebook(content, True)
    find_untested(content)
    check_markdown(f"# T\n```python\n{source}\n```\n")
    assert read_cells(content)


def test_markdown_rules() -> None:
    """AC-7: Markdown lessons need a title, a description, sections and safe code."""
    good = (
        "# Digest\n\n"
        + "This page explains one recent idea in plain words for learners. " * 3
        + "\n\n## Why\nText.\n\n## How\n```python\nprint(1)\n```\n"
    )
    assert check_markdown(good) == ()
    bad = f"## only\n```python\nimport subprocess\n```\n{FAKE_KEY}\n```"
    rules = {v.rule for v in check_markdown(bad)}
    assert rules >= {"title", "description", "sections", "fence", "dangerous-call", "secret"}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("import os\nif os.getenv('OPENAI_API_KEY'):\n    print(1)", "OPENAI_API_KEY"),
        ("from openai import OpenAI\nclient = OpenAI()", "API key"),
        ("class MockLLM:\n    pass", "mocked"),
        ("from unittest.mock import MagicMock", "mocked"),
        (
            "from anthropic import Anthropic\ndef ask(c, q):\n    return c.messages.create(q)",
            "ask",
        ),
        (
            "from openai import OpenAI\ndef embed(t):\n    return OpenAI().embeddings.create(t)\n"
            "def pipeline(t):\n    return embed(t)",
            "embed",
        ),
    ],
)
def test_untested_code_is_described(source: str, expected: str) -> None:
    """AC-10: code a run cannot prove is named with its cell."""
    notes = find_untested(_with(source))
    assert any(expected in note and note.startswith("cell ") for note in notes), notes


def test_called_sdk_function_is_not_reported_as_uncalled() -> None:
    """AC-10: a function that is called is not listed as never called."""
    source = "import litellm\ndef ask(q):\n    return litellm.completion(q)\nprint(ask('hi'))"
    assert not any("never called" in n for n in find_untested(_with(source)))
    assert find_untested("# Markdown page") == ()
