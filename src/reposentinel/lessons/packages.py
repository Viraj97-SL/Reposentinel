"""Which PyPI projects a notebook needs. A wrong name here would reach readers."""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator, Sequence

from reposentinel.lessons.models import Cell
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
# Projects a lesson may use without a person adding them here first. An import name is
# only a guess at a project name, and a wrong guess can be someone else's package.
KNOWN_PROJECTS = frozenset(
    """
    accelerate aiohttp anthropic arviz autogen-agentchat bertopic bitsandbytes catboost chromadb
    cohere colpali-engine crewai dask datasets deepspeed diffusers dspy duckdb evaluate evidently fastapi feast fairlearn flashrank
    gensim gradio great-expectations groq hera httpx huggingface-hub hvplot imbalanced-learn
    instructor ipywidgets jax jinja2 joblib jupyter keras kfp langchain
    langchain-anthropic langchain-classic langchain-community langchain-core langchain-experimental langchain-google-genai langchain-openai
    langchain-text-splitters langfuse langgraph lightgbm lightning lime litellm llama-index loguru
    matplotlib mcp mistralai mlflow mlxtend nbformat networkx nltk numba numpy onnx onnxruntime
    openai opentelemetry-api opentelemetry-sdk optuna pandas pandera peft pgvector pinecone plotly
    polars prefect presidio-analyzer presidio-anonymizer prometheus-client prophet pyarrow pydantic
    pydantic-ai pydantic-settings pymc pyspark pytest qdrant-client ragas rank-bm25 ray redis requests rich
    safetensors scipy seaborn sentence-transformers sentencepiece shap smolagents spacy sqlalchemy starlette
    statsmodels streamlit sympy tenacity tensorflow tiktoken timm tokenizers torch torchaudio
    torchmetrics torchvision tqdm transformers trl typer uvicorn vllm wandb weaviate-client xgboost
    """.split()
) | frozenset(DISTRIBUTIONS.values())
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


def _cell_packages(cell: Cell) -> set[str]:
    if cell.kind != "code":
        return set()
    modules = _imported_modules(split_magics(cell.source)[0])
    return {*_pip_names(cell.source), *(name for m in modules if (name := _project(m)))}


def required_packages(content: str) -> tuple[str, ...]:
    """PyPI projects the notebook's code imports or installs, sorted."""
    found = set().union(*(_cell_packages(cell) for cell in read_cells(content)))
    return tuple(sorted(found, key=str.lower))


def unknown_packages(cells: Sequence[Cell]) -> Iterator[tuple[int, str, str]]:
    """Packages nobody has approved, so that a made-up name never reaches a reader."""
    for index, cell in enumerate(cells):
        for name in sorted(_cell_packages(cell)):
            if re.sub(r"[-_.]+", "-", name).lower() not in KNOWN_PROJECTS:
                yield index, "package", f"{name!r} is not an approved package; use another"
