"""The outdated-code scan, ranking, work order and rescan (SPEC-004)."""

from __future__ import annotations

import json
import time
from datetime import date

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from structlog.testing import capture_logs

from reposentinel.curriculum.homes import load_curriculum
from reposentinel.curriculum.models import Operation, RepoMap
from reposentinel.curriculum.outdated import (
    Finding,
    eligible_paths,
    load_rules,
    rank,
    remaining,
    scan,
    work_order,
)
from reposentinel.curriculum.placement import place
from reposentinel.curriculum.repo_map import build_repo_map

RULES = load_rules()
TODAY = date(2026, 12, 23)
DEEP_DIVE = "03_AI_Engineer/intermediate/02_langchain_deep_dive.ipynb"
LLAMA = "03_AI_Engineer/intermediate/05_llamaindex.ipynb"
DEPLOY = "03_AI_Engineer/beginner/05_deploy_ai_app.ipynb"
REASONING = "03_AI_Engineer/advanced/07_reasoning_models.ipynb"
README = "03_AI_Engineer/intermediate/README.md"


def notebook(cells: dict[int, str], markdown: tuple[int, ...] = ()) -> str:
    """A notebook with *cells* at those indexes and filler everywhere else."""
    return json.dumps(
        {
            "cells": [
                {
                    "cell_type": "markdown" if i in markdown else "code",
                    "metadata": {},
                    "source": cells.get(i, "x = 1"),
                }
                for i in range(max(cells) + 1)
            ],
            "nbformat": 4,
        }
    )


# The cells listed in SPEC-004 section 1, cut down to the lines that matter.
DEEP_DIVE_CELLS = {
    1: "# Deep dive",
    5: (
        "class Ensemble(BaseRetriever):\n"
        "    def _get_relevant_documents(self, query, *, run_manager):\n"
        "        for retriever in self.retrievers:\n"
        "            docs = retriever.get_relevant_documents(query)\n"
        "print('implement _get_relevant_documents(query)')"
    ),
    7: (
        "from langchain.output_parsers import PydanticOutputParser, "
        "CommaSeparatedListOutputParser\n"
        "from langchain_core.output_parsers import JsonOutputParser\n"
        "from langchain.output_parsers import RetryWithErrorOutputParser"
    ),
    9: (
        "from langchain.text_splitter import RecursiveCharacterTextSplitter\n"
        "from langchain_core.documents import Document\n"
        "from langchain.retrievers.document_compressors import EmbeddingsFilter\n"
        "from langchain.retrievers import ContextualCompressionRetriever"
    ),
    11: (
        "from langchain.chains import create_retrieval_chain\n"
        "from langchain.chains.combine_documents import create_stuff_documents_chain"
    ),
}
LLAMA_CELLS = {
    11: (
        "from llama_index.core import KnowledgeGraphIndex, StorageContext\n"
        "def build(docs: list) -> KnowledgeGraphIndex:\n"
        "    return KnowledgeGraphIndex.from_documents(docs)"
    )
}
DEPLOY_CELLS = {
    9: (
        "from pydantic_settings import BaseSettings\n"
        "class AppSettings(BaseSettings):\n"
        "    llm_model: str = 'gpt-4o'\n"
        "    class Config:\n"
        "        env_file = '.env'"
    )
}
SNAPSHOT = {
    DEEP_DIVE: notebook(DEEP_DIVE_CELLS, markdown=(1,)),
    LLAMA: notebook(LLAMA_CELLS),
    DEPLOY: notebook(DEPLOY_CELLS),
}


def found(code: str) -> list[tuple[str, str]]:
    """``(rule id, old name)`` for one code cell."""
    return [(f.rule_id, f.name) for f in scan({"a.ipynb": notebook({0: code})}, RULES).findings]


def names(code: str) -> list[str]:
    return [name for _, name in found(code)]


def repo_map(files: dict[str, str | None]) -> RepoMap:
    return build_repo_map(files, "sha", load_curriculum())


def test_snapshot_gives_the_ten_notebook_findings() -> None:
    """AC-2, FR-2, G1."""
    result = scan(SNAPSHOT, RULES)
    assert [(f.path, f.cell, f.name) for f in result.findings] == [
        (DEPLOY, 9, "class Config"),
        (DEEP_DIVE, 5, "get_relevant_documents"),
        (DEEP_DIVE, 7, "langchain.output_parsers"),
        (DEEP_DIVE, 7, "langchain.output_parsers"),
        (DEEP_DIVE, 9, "langchain.text_splitter"),
        (DEEP_DIVE, 9, "langchain.retrievers.document_compressors"),
        (DEEP_DIVE, 9, "langchain.retrievers"),
        (DEEP_DIVE, 11, "langchain.chains"),
        (DEEP_DIVE, 11, "langchain.chains.combine_documents"),
        (LLAMA, 11, "KnowledgeGraphIndex"),
    ]
    assert result.skipped == ()


def test_findings_carry_the_source_and_the_date() -> None:
    """G4, FR-9."""
    first = scan(SNAPSHOT, RULES).findings[0]
    assert first.source.startswith("https://") and first.checked == TODAY
    assert first.replacement and first.where == "cell 9"


@pytest.mark.parametrize(
    "code",
    [
        "# from langchain.chains import LLMChain\nx = 1",
        "print('from langchain.chains import LLMChain')",
        "text = '''import google.generativeai\nretriever.get_relevant_documents(q)'''",
        "from langchain_core.prompts import ChatPromptTemplate",
        "from langchain_community.retrievers import BM25Retriever",
        "from langchain_classic.chains import create_retrieval_chain",
        "from langchain_text_splitters import RecursiveCharacterTextSplitter",
        "from langchain.agents import create_agent\nfrom langchain.tools import tool",
        "from langchain import agents",
        "from .langchain.chains import x",
        "import langchain_chains",
        "class Config:\n    pass",
        "from pydantic import BaseModel\nclass A(BaseModel):\n    class Config:\n        x = 1",
        "from mine import KnowledgeGraphIndex\nKnowledgeGraphIndex()",
        "from mine import AgentExecutor\nAgentExecutor()",
        "def _get_relevant_documents(q): ...\nretriever.invoke(q)",
    ],
)
def test_no_false_alarm(code: str) -> None:
    """AC-3, FR-2."""
    assert found(code) == []


def test_old_name_in_a_markdown_cell_is_ignored() -> None:
    """AC-3."""
    content = notebook({0: "```python\nimport google.generativeai\n```"}, markdown=(0,))
    assert scan({"a.ipynb": content}, RULES).findings == ()


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("import langchain.chains as c", ["langchain.chains"]),
        ("from langchain import chains", ["langchain.chains"]),
        (
            "from langchain.chains.retrieval_qa.base import X",
            ["langchain.chains.retrieval_qa.base"],
        ),
        ("import google.generativeai as genai", ["google.generativeai"]),
        ("from google import generativeai", ["google.generativeai"]),
        ("from langchain import hub", ["langchain.hub"]),
        (
            "from langchain.agents import create_openai_tools_agent",
            ["langchain.agents.create_openai_tools_agent"],
        ),
        ("from langchain.tools import Tool, tool", ["langchain.tools.Tool"]),
        (
            "from langchain.agents import AgentExecutor, create_react_agent",
            ["langchain.agents.AgentExecutor", "langchain.agents.create_react_agent"],
        ),
        (
            "from langgraph.prebuilt import create_react_agent as build",
            ["langgraph.prebuilt.create_react_agent"],
        ),
        ("import llama_index.core as li\nli.KnowledgeGraphIndex([])", ["KnowledgeGraphIndex"]),
        (
            "import pydantic_settings as ps\nclass A(ps.BaseSettings):\n class Config: pass",
            ["class Config"],
        ),
        ("%pip install langchain\nimport langchain.memory", ["langchain.memory"]),
    ],
)
def test_aliases_and_submodules(code: str, expected: list[str]) -> None:
    """FR-2."""
    assert names(code) == expected


def test_an_alias_from_an_earlier_cell_is_resolved() -> None:
    """FR-2: cells share a namespace."""
    cells = {
        0: "from llama_index.core import KnowledgeGraphIndex as KG",
        2: "KG.from_documents([])",
    }
    result = scan({"a.ipynb": notebook(cells)}, RULES)
    assert [(f.cell, f.name) for f in result.findings] == [
        (0, "KnowledgeGraphIndex"),
        (2, "KnowledgeGraphIndex"),
    ]


@pytest.mark.parametrize(
    "code",
    [
        'client.chat.completions.create(model="gpt-4o", messages=[])',
        'from langchain_openai import ChatOpenAI\nllm = ChatOpenAI(model="gpt-4o")',
        'from langchain_openai import ChatOpenAI\nllm = ChatOpenAI(model_name="gpt-4o")',
        'from openai import OpenAI\nOpenAI().responses.create(model="gpt-4o", input="x")',
        'import litellm\nlitellm.completion(model="openai/gpt-4o", messages=[])',
    ],
)
def test_model_name_passed_to_an_sdk_is_found(code: str) -> None:
    """AC-4, FR-3."""
    assert names(code) == ["gpt-4o"]


@pytest.mark.parametrize(
    "code",
    [
        'MODEL = "gpt-4o"',
        'router = Router(model="gpt-4o")',
        'config = dict(model="gpt-4o")',
        'simulate(model="gpt-4o", tokens=3)',
        'PRICES = {"model": "gpt-4o"}',
        "client.chat.completions.create(model=MODEL)",
        'client.chat.completions.create(model="gpt-4o-2099")',
        'client.chat.completions.create(user="gpt-4o")',
        "print(\"client.chat.completions.create(model='gpt-4o')\")",
    ],
)
def test_model_name_elsewhere_is_not_found(code: str) -> None:
    """AC-4, FR-3: as in the simulated router of 07_reasoning_models."""
    assert found(code) == []


def test_reasoning_notebook_cells_give_no_model_finding() -> None:
    """AC-4: the shapes used in cells 4, 6 and 8 of 07_reasoning_models."""
    cells = {
        4: "def simulate(model: str = 'o3-mini'): ...\nsimulate(model='o3')",
        6: "COSTS = {'gpt-4o': 2.5}\nroutes = [Route(model='gpt-4o-mini')]",
        8: "for name in ('o3', 'gpt-4o'):\n    print(simulate(model=name))",
    }
    assert scan({REASONING: notebook(cells)}, RULES).findings == ()


def test_fenced_python_is_scanned_and_reports_the_block_line() -> None:
    """FR-2: other languages and unlabelled blocks are not Python."""
    page = (
        "# T\n\n```python\nx = 1\nfrom langchain.chains import LLMChain\n```\n"
        "```text\nimport langchain.memory\n```\n```\nimport langchain.schema\n```\n"
        "import langchain.storage\n"
    )
    (finding,) = scan({README: page}, RULES).findings
    assert (finding.cell, finding.line, finding.where) == (None, 3, "line 3")


def test_a_before_example_can_be_ignored_per_file() -> None:
    """SPEC-004 section 10."""
    page = "```python\nimport google.generativeai as genai\n```\n"
    path = "11_Recent_Topics/migration_guides/gemini_to_gemini4.md"
    assert scan({path: page}, RULES).findings == ()
    assert len(scan({README: page}, RULES).findings) == 1


@pytest.mark.parametrize(
    ("content", "path"),
    [
        ("{not json", "bad.ipynb"),
        (None, "large.ipynb"),
        (notebook({0: "def (:"}), "syntax.ipynb"),
        ("```python\ndef (:\n```\n", "syntax.md"),
    ],
)
def test_unreadable_content_is_logged_and_the_scan_continues(
    content: str | None, path: str
) -> None:
    """AC-18, NFR-2."""
    with capture_logs() as logs:
        result = scan({path: content, DEEP_DIVE: SNAPSHOT[DEEP_DIVE]}, RULES)
    assert [s.path for s in result.skipped] == [path]
    assert any(entry.get("path") == path for entry in logs)
    assert len(result.findings) == 8


def test_other_files_are_not_read() -> None:
    """FR-2."""
    result = scan({"a.py": "import google.generativeai", "x.png": None}, RULES)
    assert result.findings == () and result.skipped == ()


def test_a_large_snapshot_is_scanned_within_ten_seconds() -> None:
    """AC-17, NFR-1: no model is involved; 100 notebooks and 150 pages."""
    page = "```python\nfrom langchain.chains import LLMChain\n```\n" * 3
    big = notebook({i: DEEP_DIVE_CELLS[9] for i in range(30)})
    files: dict[str, str | None] = {f"n/{i}.ipynb": big for i in range(100)}
    files |= {f"p/{i}.md": page for i in range(150)}
    start = time.perf_counter()
    assert scan(files, RULES).findings
    assert time.perf_counter() - start < 10


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.text(), st.sampled_from(["a.ipynb", "a.md"]))
def test_scan_never_raises_on_any_file(text: str, path: str) -> None:
    """NFR-2."""
    scan({path: text}, RULES)


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.text())
def test_scan_never_raises_on_any_code(code: str) -> None:
    """NFR-2, NFR-3: arbitrary text in a cell and in a fence."""
    scan({"a.ipynb": notebook({0: code}), "a.md": f"```python\n{code}\n```"}, RULES)


def test_the_deep_dive_ranks_first() -> None:
    """AC-5, FR-4: broken beats deprecated."""
    files = {**SNAPSHOT, README: "```python\nimport langchain.chains\n```"}
    eligible = eligible_paths(repo_map(files), load_curriculum())
    ranked = rank(scan(files, RULES).findings, eligible, TODAY)
    assert [c.path for c in ranked] == [DEEP_DIVE, DEPLOY, LLAMA]
    assert len(ranked[0].findings) == 8


def _finding(path: str, severity: str, effective: date | None = None) -> Finding:
    base = scan(SNAPSHOT, RULES).findings[0]
    update = {"path": path, "severity": severity, "effective": effective}
    return Finding.model_validate(base.model_dump() | update)


def test_ranking_order() -> None:
    """FR-4: severity, then date, then count, then path."""
    soon, later = date(2027, 1, 14), date(2027, 3, 1)
    findings = [
        _finding("d", "scheduled", later),
        _finding("c", "scheduled", soon),
        _finding("b", "broken"),
        _finding("a", "broken"),
        _finding("e", "broken"),
        _finding("e", "broken"),
        _finding("f", "deprecated"),
        _finding("g", "scheduled", date(2026, 12, 1)),
    ]
    ranked = rank(findings, set("abcdefg"), TODAY)
    # g's date has passed, so it fails today.
    assert [c.path for c in ranked] == ["g", "e", "a", "b", "c", "d", "f"]


@pytest.mark.parametrize("path", [DEEP_DIVE, LLAMA, DEPLOY])
def test_work_order_deepens_the_lesson_and_passes_placement(path: str) -> None:
    """AC-6, FR-5: built by code, no model call."""
    files = repo_map({**SNAPSHOT})
    findings = scan(SNAPSHOT, RULES).findings
    order = work_order(path, findings, files)
    assert order.operation is Operation.DEEPEN and order.closest_lessons == (path,)
    assert place(order, files, load_curriculum()).path == path
    text = " ".join(order.objectives)
    for item in (f for f in findings if f.path == path):
        assert item.name in text and item.replacement in text and item.where.split()[1] in text


def test_work_order_holds_many_findings_and_a_long_title() -> None:
    """FR-5: all findings are named within the order's limits."""
    imports = [r.match[0] for r in RULES if r.kind == "import"]
    title = {0: "# " + "Very long title " * 20}
    content = notebook({**title, 1: "\n".join(f"import {m}" for m in imports)}, markdown=(0,))
    files = repo_map({DEEP_DIVE: content})
    order = work_order(DEEP_DIVE, scan({DEEP_DIVE: content}, RULES).findings, files)
    assert len(order.objectives) <= 8 and len(order.search_queries) <= 6
    assert all(module in " ".join(order.objectives) for module in imports)
    assert place(order, files, load_curriculum()).path == DEEP_DIVE


def test_work_order_needs_a_finding_in_that_lesson() -> None:
    """FR-5."""
    with pytest.raises(ValueError, match="no findings"):
        work_order(DEEP_DIVE, (), repo_map(SNAPSHOT))


def test_rescan_of_a_fixed_draft_is_clean() -> None:
    """FR-7."""
    findings = scan(SNAPSHOT, RULES).findings
    fixed = notebook({7: "from langchain_classic.output_parsers import RetryWithErrorOutputParser"})
    assert remaining(fixed, DEEP_DIVE, findings, RULES).clean


def test_rescan_names_what_is_left_and_what_is_new() -> None:
    """AC-8, FR-7: the reason names the cell."""
    findings = scan(SNAPSHOT, RULES).findings
    draft = notebook(
        {11: "from langchain.chains import create_retrieval_chain", 12: "import langchain.memory"}
    )
    result = remaining(draft, DEEP_DIVE, findings, RULES)
    assert [(f.cell, f.name) for f in result.still_present] == [(11, "langchain.chains")]
    assert [(f.cell, f.name) for f in result.new] == [(12, "langchain.memory")]
    assert not result.clean
    assert "cell 11: langchain.chains" in result.reason and "cell 12" in result.reason


def test_rescan_does_not_pass_a_draft_it_cannot_read() -> None:
    """FR-7, NFR-2: code that cannot be parsed cannot be cleared."""
    findings = scan(SNAPSHOT, RULES).findings
    draft = notebook({11: "from langchain.chains import (x"})
    result = remaining(draft, DEEP_DIVE, findings, RULES)
    assert not result.clean and "cell 11" in result.reason
