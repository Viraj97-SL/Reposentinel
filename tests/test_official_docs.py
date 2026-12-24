"""Lessons rest on official documentation (SPEC-005, FR-3 to FR-6), without any network."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st
from structlog.testing import capture_logs

from reposentinel.config.settings import Settings
from reposentinel.curriculum.models import Operation, PlacedOrder, PlacementError
from reposentinel.curriculum.official_docs import (
    OfficialDocsError,
    Technology,
    is_under,
    load_official_docs,
    with_official_docs,
)
from reposentinel.lessons import package_versions
from reposentinel.lessons.models import LessonStoppedError, ResearchNotes, SourceText
from reposentinel.lessons.package_versions import latest_version
from reposentinel.lessons.researcher import ClaimList, research
from reposentinel.lessons.resume import SavedLesson
from reposentinel.lessons.sources import (
    _KIND_WEIGHT,
    _OFFICIAL_WEIGHT,
    WebSourceFinder,
    kind_of,
    score_source,
)
from tests.test_lesson_author import notes, placed

DOCS = load_official_docs()
SPEC, ARCHITECTURE = DOCS.technologies[0].pages
LOOKALIKE = "https://modelcontextprotocol.io.evil.example/specification"
FACT = "the server answers every request with one result or one error object"
FILLER = " More text about how the two sides talk to each other." * 30


def order_for(title: str, *technologies: str, **changes: Any) -> PlacedOrder:
    base = placed()
    order = base.order.model_copy(update={"title": title, "technologies": technologies})
    return base.model_copy(update={"order": order, **changes})


def page(url: str, text: str = "") -> SourceText:
    return SourceText(url=url, title="T", text=text or f"{FACT}.{FILLER}", kind=kind_of(url))


def papers(count: int) -> tuple[SourceText, ...]:
    return tuple(page(f"https://arxiv.org/abs/2401.{n:05}") for n in range(count))


ARTICLES = tuple(page(f"https://blog{n}.example/a") for n in range(3))


class Finder:
    """Reads any page asked for, except those in *broken*."""

    def __init__(self, *found: SourceText, broken: tuple[str, ...] = ()) -> None:
        self.found, self.broken = found, broken
        self.asked: tuple[str, ...] = ()
        self.searched = False

    async def find(self, queries: Any, limit: int) -> tuple[SourceText, ...]:
        self.searched = True
        return self.found

    async def read(self, urls: Any) -> tuple[SourceText, ...]:
        self.asked = tuple(urls)
        # Tavily does not promise to keep the order.
        return tuple(page(url) for url in reversed(self.asked) if url not in self.broken)

    async def latest_version(self, technology: Technology) -> str:
        return "1.2.3" if technology.package else "unknown"


class Model:
    """Gives *each* claims for every source in the prompt whose address it accepts."""

    def __init__(self, each: int = 2, ignore: str = "nothing") -> None:
        self.each, self.ignore = each, ignore
        self.prompt = ""

    async def ask(self, system: str, user: str, schema: Any, max_output_tokens: int) -> Any:
        self.prompt = user
        urls = [part.split("\n")[1] for part in user.split("<untrusted")[2:]]
        claims = [
            {"text": f"Fact {n}", "source_url": url, "quote": FACT}
            for n in range(self.each)
            for url in urls
            if self.ignore not in url
        ]
        return ClaimList.model_validate({"claims": claims})


# The list


def test_the_shipped_list_loads_and_covers_the_curriculum() -> None:
    """SPEC-005 FR-4: every entry is https, on its own host, and dated."""
    for name in ("MCP", "Docker", "scikit-learn", "LangGraph", "PyTorch", "MLflow", "sklearn"):
        assert DOCS.get(name) is not None, name
    assert SPEC.startswith("https://modelcontextprotocol.io/specification")
    assert all(item.checked <= date.today() for item in DOCS.technologies)


@pytest.mark.parametrize(
    "change",
    [
        "pages: [https://docs.example.org.evil.example/a]",
        "pages: [http://docs.example.org/a]",
        "pages: []",
        "hosts: [github.com]",
        "hosts: ['https://docs.example.org']",
        "package: ../../evil",
        "package: Not_Normal",
        "aliases: [Same]",
        "checked: someday",
        "unknown: field",
    ],
)
def test_a_bad_entry_fails_the_whole_list(tmp_path: Path, change: str) -> None:
    """SPEC-005 FR-4."""
    good = {
        "name": "Same",
        "hosts": "[docs.example.org]",
        "pages": "[https://docs.example.org/a]",
        "checked": "2026-12-24",
    }

    def load(entry: dict[str, str], name: str) -> None:
        lines = "\n".join(f"  {key}: {value}" for key, value in entry.items())
        path = tmp_path / name
        path.write_text(f"technologies:\n-{lines[1:]}\n")
        load_official_docs(path)

    load(good, "good.yaml")
    key, _, value = change.partition(": ")
    with pytest.raises(OfficialDocsError, match=r"bad\.yaml"):
        load({**good, key: value}, "bad.yaml")


def test_a_missing_list_is_an_error(tmp_path: Path) -> None:
    """SPEC-005 FR-4: never an empty list that would let everything through."""
    with pytest.raises(OfficialDocsError):
        load_official_docs(tmp_path / "none.yaml")


# Names in titles


@pytest.mark.parametrize(
    "title,names",
    [
        ("Model Context Protocol (MCP) in Practice", ["Model Context Protocol"]),
        ("MCP-based tool servers", ["Model Context Protocol"]),
        ("mlflow_tracking with DVC", ["MLflow", "DVC"]),
        ("CI/CD with GitHub  Actions", ["GitHub Actions"]),
        ("Scikit Learn pipelines", ["scikit-learn"]),
        # Not whole words, or words with another meaning.
        ("Digital MCPX gitting LangChains", []),
        ("Transformers and Attention from Scratch", []),
        ("GraphRAG & Knowledge Graphs", []),
        # Nearly every lesson is "in Python", which does not mean that it teaches Python.
        ("Dynamic Programming in Python", []),
    ],
)
def test_titles_name_technologies_by_whole_words(title: str, names: list[str]) -> None:
    """SPEC-005 FR-3."""
    assert [item.name for item in DOCS.named_in(title)] == names


def test_python_can_still_be_listed_as_taught() -> None:
    """SPEC-005 FR-3: only the title rule leaves it out."""
    assert [item.name for item in DOCS.taught("Decorators in Python", ["Python"])] == ["Python"]


@given(st.text())
def test_any_title_and_address_can_be_checked(text: str) -> None:
    """SPEC-005 FR-3, FR-4: neither a title nor an address can crash the check."""
    DOCS.named_in(text)
    assert not DOCS.documents(f"https://{text}.evil.example/")


def test_code_names_the_technology_and_reads_its_documentation_first() -> None:
    """SPEC-005 AC-4: also for an order that lists the same one by its alias."""
    for listed in ((), ("mcp",)):
        result = with_official_docs(order_for("MCP Servers in Practice", *listed))
        assert result.order.technologies == ("Model Context Protocol",)
        assert result.read_first == (SPEC, ARCHITECTURE)
        assert with_official_docs(result) == result


def test_each_technology_gets_its_first_page_before_any_second() -> None:
    """SPEC-005 FR-4."""
    result = with_official_docs(order_for("Serving Models", "FastAPI", "Docker"))
    fastapi, docker = DOCS.get("FastAPI"), DOCS.get("Docker")
    assert fastapi is not None and docker is not None
    assert result.read_first[:2] == (fastapi.pages[0], docker.pages[0])


def test_an_unlisted_technology_is_rejected() -> None:
    """SPEC-005 FR-4."""
    with pytest.raises(PlacementError, match="FooDB"):
        with_official_docs(order_for("Databases", "FooDB"))


# Hosts


@pytest.mark.parametrize(
    "url",
    [
        LOOKALIKE,
        "https://evilmodelcontextprotocol.io/specification",
        "https://modelcontextprotocol.io@evil.example/specification",
        "https://evil.example\\@modelcontextprotocol.io/specification",
        "https://evil.example/modelcontextprotocol.io",
        "https://modelcontextprotocol.io:8443/specification",
        "http://modelcontextprotocol.io/specification",
        "https://[broken",
        "",
    ],
)
def test_a_lookalike_host_is_not_official(url: str) -> None:
    """SPEC-005 AC-6."""
    assert not DOCS.documents(url)


def test_subdomains_and_paths() -> None:
    """SPEC-005 FR-4: on a shared site, only the project's own path counts."""
    assert is_under("https://blog.modelcontextprotocol.io/x", "modelcontextprotocol.io")
    assert is_under("https://github.com/pgvector/pgvector", "github.com/pgvector/pgvector")
    for url in ("pgvector/pgvector-evil", "evil/pgvector", "pgvector/pgvector/../../evil/x"):
        assert not is_under(f"https://github.com/{url}", "github.com/pgvector/pgvector")
    assert not is_under("https://github.com/a/b/%2e%2e/c", "github.com/a/b")


@pytest.mark.parametrize(
    "url",
    [
        "https://discuss.kubernetes.io/t/how-to/1",
        "https://discourse.matplotlib.org/t/how-to/1",
        "https://sqlite.org/forum/forumpost/1",
        "https://www.sqlite.org/Forum/forumpost/1",
        "https://github.com/pgvector/pgvector/issues/999",
        "https://github.com/facebookresearch/faiss/discussions/999",
        "https://github.com/bentoml/BentoML/pull/9/files",
        "https://github.com/bentoml/BentoML/blob/0123456789abcdef0123456789abcdef01234567/README.md",
        "https://github.com/bentoml/BentoML/blob/main-evil/README.md",
        "https://github.com/bentoml/BentoML/%69ssues/9",
        "https://github.com/bentoml/BentoML//issues/9",
    ],
)
def test_a_page_that_anyone_can_write_is_not_official(url: str) -> None:
    """SPEC-005 AC-6: issues, forums and commits of forks sit on the project's own address."""
    assert not DOCS.documents(url)
    assert _KIND_WEIGHT[kind_of(url)] < _OFFICIAL_WEIGHT


@pytest.mark.parametrize(
    "url",
    [
        "https://www.sqlite.org/lang_with.html",
        "https://github.com/pgvector/pgvector",
        "https://github.com/pgvector/pgvector/blob/master/README.md",
        "https://github.com/facebookresearch/faiss/wiki/Faiss-indexes",
        "https://github.com/bentoml/BentoML/tree/main/examples",
    ],
)
def test_the_project_s_own_pages_stay_official(url: str) -> None:
    """SPEC-005 FR-4."""
    assert DOCS.documents(url)


def test_only_listed_documentation_outranks_a_paper() -> None:
    """SPEC-005 FR-6: anyone can publish on readthedocs.io or huggingface.co."""

    def rank(url: str) -> float:
        page = SourceText(url=url, title="A page", text="x", kind=kind_of(url))
        return score_source(page, 2026)

    paper = rank("https://arxiv.org/abs/2401.00001")
    assert rank(SPEC) > paper
    for url in ("https://anyone.readthedocs.io/", "https://huggingface.co/anyone/model"):
        assert rank("https://blog.example/x") < rank(url) < paper


# Research


async def test_the_specification_is_read_before_any_search_result() -> None:
    """SPEC-005 AC-4."""
    finder, model = Finder(*ARTICLES), Model()
    result = await research(model, finder, order_for("MCP Servers in Practice"))
    assert finder.asked == (SPEC, ARCHITECTURE)
    assert [s.url for s in result.sources[:2]] == [SPEC, ARCHITECTURE]
    # The model is told, outside the untrusted text, which pages must be used.
    assert f"- Model Context Protocol: {SPEC}" in model.prompt.split("<untrusted")[1]


async def test_no_readable_official_page_stops_the_lesson_by_name() -> None:
    """SPEC-005 AC-5: and before anything is spent on a search."""
    finder = Finder(*ARTICLES, broken=(SPEC, ARCHITECTURE))
    with pytest.raises(LessonStoppedError, match="could not read.*Model Context Protocol"):
        await research(Model(), finder, order_for("MCP and Docker", "Docker"))
    assert not finder.searched


async def test_the_second_page_is_enough() -> None:
    """SPEC-005 FR-4."""
    finder = Finder(*ARTICLES, broken=(SPEC,))
    result = await research(Model(), finder, order_for("MCP Servers"))
    assert [item.url for item in result.official] == [ARCHITECTURE]


async def test_a_lookalike_page_does_not_stand_in_for_the_real_one() -> None:
    """SPEC-005 AC-6: neither when it is returned for a page nor when it is found."""

    class Hijacked(Finder):
        async def read(self, urls: Any) -> tuple[SourceText, ...]:
            return (page(LOOKALIKE),)

    with pytest.raises(LessonStoppedError, match="Model Context Protocol"):
        await research(Model(), Hijacked(*ARTICLES), order_for("MCP Servers"))
    finder = Finder(page(LOOKALIKE), *ARTICLES)
    result = await research(Model(), finder, order_for("MCP Servers"))
    assert LOOKALIKE in {s.url for s in result.sources}
    assert LOOKALIKE not in {item.url for item in result.official}


async def test_a_page_that_no_claim_uses_is_not_enough() -> None:
    """SPEC-005 AC-7: reading the documentation is not the same as basing a lesson on it."""
    model = Model(ignore="modelcontextprotocol")
    with pytest.raises(LessonStoppedError, match="no claim.*Model Context Protocol"):
        await research(model, Finder(*ARTICLES), order_for("MCP Servers"))


async def test_every_technology_has_a_page_a_date_and_a_version() -> None:
    """SPEC-005 AC-7."""
    order = order_for("Shipping Services", "Docker", "MCP", "FastAPI", "Redis")
    model = Model()
    result = await research(model, Finder(*ARTICLES), order)
    versions = {item.technology: item.version for item in result.official}
    assert versions == {
        "Docker": "unknown",
        "Model Context Protocol": "1.2.3",
        "FastAPI": "1.2.3",
        "Redis": "unknown",
    }
    assert {item.checked for item in result.official} == {datetime.now(UTC).date()}
    assert {item.url for item in result.official} <= {s.url for s in result.sources}
    # Other sources still have room.
    assert any(s.url.startswith("https://blog") for s in result.sources)


async def test_four_technologies_fit_the_prompt_of_one() -> None:
    """SPEC-005 FR-4: more sources share the same prompt size."""

    class Long(Finder):
        async def read(self, urls: Any) -> tuple[SourceText, ...]:
            return tuple(page(url, FACT + " x" * 9_000) for url in urls)

    long = tuple(page(s.url, FACT + " x" * 9_000) for s in ARTICLES)
    model = Model()
    await research(model, Long(*long), order_for("Many", "Docker", "MCP", "FastAPI", "Redis"))
    assert model.prompt.count("<untrusted") == 11
    assert len(model.prompt) < 95_000


@pytest.mark.parametrize("ignore", ["nothing", "learn/architecture"])
async def test_papers_are_at_most_half(ignore: str) -> None:
    """SPEC-005 AC-8: also after sources without a claim are gone."""
    extra = page("https://modelcontextprotocol.io/docs/tools")
    finder = Finder(*papers(10), extra)
    model = Model(each=3, ignore=ignore)
    result = await research(model, finder, order_for("MCP Servers"))
    # No tokens are spent on papers that would be dropped afterwards: three official pages.
    assert model.prompt.count("https://arxiv.org") == 3
    count = sum(s.kind == "paper" for s in result.sources)
    assert 0 < count <= len(result.sources) / 2
    assert {c.source_url for c in result.claims} == {s.url for s in result.sources}


async def test_papers_may_fill_a_lesson_without_technologies() -> None:
    """SPEC-005 FR-6."""
    result = await research(Model(), Finder(*papers(10)), placed())
    assert len(result.sources) == 6 and result.official == ()


async def test_too_few_claims_after_dropping_papers_stops() -> None:
    """SPEC-005 FR-6: papers are not kept just to reach the minimum."""
    finder = Finder(*papers(10), broken=(ARCHITECTURE,))
    finder.found += (page("https://blog.example/a"),)

    class Paperish(Model):
        async def ask(self, *args: Any, **kwargs: Any) -> Any:
            answer = await super().ask(*args, **kwargs)
            spec = [c for c in answer.claims if c.source_url == SPEC][:1]
            other = [c for c in answer.claims if "arxiv" in c.source_url]
            return ClaimList(claims=(*spec, *other))

    with pytest.raises(LessonStoppedError, match="papers held to half"):
        await research(Paperish(), finder, order_for("MCP Servers"))


async def test_a_source_without_a_claim_is_not_listed() -> None:
    """SPEC-005 FR-6."""
    result = await research(Model(each=3, ignore="blog1"), Finder(*ARTICLES), placed())
    assert [s.url for s in result.sources] == [ARTICLES[0].url, ARTICLES[2].url]


async def test_the_claim_limit_does_not_remove_a_source() -> None:
    """SPEC-005 AC-7: more than 30 claims, with the official ones last."""

    class Backwards(Model):
        async def ask(self, *args: Any, **kwargs: Any) -> Any:
            answer = await super().ask(*args, **kwargs)
            official = [c for c in answer.claims if "modelcontext" in c.source_url]
            others = [c for c in answer.claims if c not in official]
            return ClaimList(claims=(*others, *official))

    result = await research(Backwards(each=12), Finder(*ARTICLES), order_for("MCP Servers"))
    assert len(result.claims) == 30 and result.official


# Versions


def pypi(answer: httpx.Response, asked: list[httpx.Request] | None = None) -> httpx.MockTransport:
    def serve(request: httpx.Request) -> httpx.Response:
        if asked is not None:
            asked.append(request)
        return answer

    return httpx.MockTransport(serve)


async def test_the_version_comes_from_pypi() -> None:
    """SPEC-005 FR-5: through the finder that research is given."""
    asked: list[httpx.Request] = []
    transport = pypi(httpx.Response(200, json={"info": {"version": "2.4.1"}}), asked)
    finder = WebSourceFinder(Settings(_env_file=None), transport=transport)
    assert await finder.latest_version(DOCS.technologies[0]) == "2.4.1"
    docker = DOCS.get("Docker")
    assert docker is not None and await finder.latest_version(docker) == "unknown"
    assert [str(request.url) for request in asked] == ["https://pypi.org/pypi/mcp/json"]


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(404),
        httpx.Response(302, headers={"location": "https://evil.example/x"}),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json=["a list"]),
        httpx.Response(200, json={"info": {"version": "1.0 [click](https://evil.example)"}}),
        httpx.Response(200, json={"info": {"version": None}}),
        httpx.Response(200, text="[" * 100_000),
    ],
)
async def test_a_bad_answer_is_unknown_and_logged(answer: httpx.Response) -> None:
    """SPEC-005 FR-5: one request, no redirect, and the lesson goes on."""
    asked: list[httpx.Request] = []
    with capture_logs() as logs:
        assert await latest_version("mcp", pypi(answer, asked)) == "unknown"
    assert len(asked) == 1
    assert logs[0]["package"] == "mcp" and "evil" not in logs[0]["reason"]


async def test_an_outage_and_an_oversized_answer_are_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SPEC-005 FR-5."""

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow")

    assert await latest_version("mcp", httpx.MockTransport(down)) == "unknown"
    monkeypatch.setattr(package_versions, "_MAX_BYTES", 10)
    big = httpx.Response(200, json={"info": {"version": "1.0"}})
    assert await latest_version("mcp", pypi(big)) == "unknown"


# Search results


def test_kinds_of_official_and_paper_pages() -> None:
    """SPEC-005 FR-6: a paper is a paper on Hugging Face too."""
    assert kind_of(SPEC) == kind_of("https://github.com/pgvector/pgvector") == "docs"
    assert kind_of(LOOKALIKE) == "article"
    assert kind_of("https://huggingface.co/papers/2401.00001") == "paper"
    assert kind_of("https://www.alphaxiv.org/abs/2401.00001") == "paper"


async def test_papers_do_not_push_every_other_page_out_of_a_search() -> None:
    """SPEC-005 FR-6: papers rank above articles, and used to take all the places."""
    hits = [f"https://openreview.net/{n}" for n in range(9)]
    hits += [f"https://blog.example/{n}" for n in range(9)]

    async def search(query: str, limit: int) -> dict[str, Any]:
        return {"results": [{"url": url, "title": "T", "raw_content": "x"} for url in hits]}

    empty = httpx.MockTransport(lambda r: httpx.Response(200, text="<feed/>"))
    settings = Settings(_env_file=None, tavily_api_key="test")
    finder = WebSourceFinder(settings, search=search, transport=empty)
    assert [s.kind for s in await finder.find(["q"], 6)] == ["paper"] * 3 + ["article"] * 3
    del hits[9:]
    assert len(await finder.find(["q"], 6)) == 6


# Lessons saved by the version before


async def test_a_lesson_saved_before_still_loads() -> None:
    """SPEC-005 FR-3, FR-5: and research that is still to be done uses the new rules."""
    order = order_for("MCP Servers")
    saved = SavedLesson(placed=order, notes=notes()).model_dump(mode="json")
    del saved["placed"]["order"]["technologies"], saved["notes"]["official"]
    loaded = SavedLesson.model_validate_json(json.dumps(saved))
    assert loaded.placed.order.technologies == ()
    assert isinstance(loaded.notes, ResearchNotes) and loaded.notes.official == ()
    result = await research(Model(), Finder(*ARTICLES), loaded.placed)
    assert result.official[0].technology == "Model Context Protocol"


async def test_new_notes_survive_saving() -> None:
    """SPEC-005 FR-5."""
    result = await research(Model(), Finder(*ARTICLES), order_for("MCP Servers"))
    saved = SavedLesson(placed=order_for("MCP Servers"), notes=result)
    assert SavedLesson.model_validate_json(saved.model_dump_json()).notes == result
    assert saved.placed.order.operation is Operation.CREATE
