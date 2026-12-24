"""Finding full source text (FR-6), without any network."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from reposentinel.config.settings import Settings
from reposentinel.lessons.models import LessonStoppedError, SourceText
from reposentinel.lessons.sources import (
    MAX_SOURCE_CHARS,
    WebSourceFinder,
    canonical_key,
    html_to_text,
    kind_of,
    score_source,
)
from reposentinel.utils.untrusted import clean_text, untrusted

FEED = """<feed xmlns="http://www.w3.org/2005/Atom"><entry>
<id>http://arxiv.org/abs/2401.00001v2</id><published>2024-01-02T00:00:00Z</published>
<title>A  Paper
 Title</title><summary>The abstract.</summary></entry></feed>"""
PAPER_PAGE = "<nav>menu</nav><p>Skip to content</p><h6>Abstract</h6><h2>Method</h2><p>The full  paper body.</p><script>x()</script>"


def hit(url: str, text: str | None = "page text", **extra: Any) -> dict[str, Any]:
    return {"url": url, "title": "A page", "raw_content": text, **extra}


async def find(
    hits: list[dict[str, Any]] | Exception,
    arxiv: Any = lambda request: httpx.Response(200, text=FEED),
    key: str = "test",
    limit: int = 10,
    queries: tuple[str, ...] = ("bm25 ranking",),
) -> tuple[SourceText, ...]:
    async def search(query: str, count: int) -> dict[str, Any]:
        if isinstance(hits, Exception):
            raise hits
        return {"results": hits}

    async def no_sleep(seconds: float) -> None:
        assert seconds >= 3

    finder = WebSourceFinder(
        Settings(_env_file=None, tavily_api_key=key),
        search=search,
        transport=httpx.MockTransport(arxiv),
        sleep=no_sleep,
    )
    return await finder.find(queries, limit)


def down(request: httpx.Request) -> httpx.Response:
    return httpx.Response(503)


async def test_arxiv_papers_get_their_full_text() -> None:
    """FR-6: the paper itself is read, not only its abstract."""

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/html/2401.00001":
            return httpx.Response(200, text=PAPER_PAGE)
        return httpx.Response(200, text=FEED)

    (paper,) = await find([], serve)
    assert paper.text == "Abstract\nMethod\nThe full paper body." and paper.title == "A Paper Title"
    assert paper.url == "https://arxiv.org/abs/2401.00001" and paper.kind == "paper"


async def test_abstract_is_kept_when_there_is_no_html_version() -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        found = request.url.path == "/api/query"
        return httpx.Response(200 if found else 404, text=FEED)

    assert (await find([], serve))[0].text == "The abstract."


@pytest.mark.parametrize("target", ["http://169.254.169.254/x", "https://evil.example/x"])
async def test_redirects_never_leave_arxiv(target: str) -> None:
    """NFR-2."""
    asked: list[str] = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        if request.url.path == "/api/query":
            return httpx.Response(200, text=FEED)
        return httpx.Response(302, headers={"location": target})

    assert (await find([], serve))[0].text == "The abstract."
    assert set(asked) <= {"arxiv.org", "export.arxiv.org"}


async def test_oversized_page_and_redirect_loop_keep_the_abstract() -> None:
    def big(request: httpx.Request) -> httpx.Response:
        found = request.url.path == "/api/query"
        return httpx.Response(200, text=FEED if found else "x" * 5_000_001)

    def loop(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/query":
            return httpx.Response(200, text=FEED)
        return httpx.Response(302, headers={"location": str(request.url)})

    assert (await find([], big))[0].text == "The abstract."
    assert (await find([], loop))[0].text == "The abstract."


async def test_unusable_results_are_dropped_and_duplicates_merged() -> None:
    found = await find(
        [
            hit("https://www.example.com/a/", "short"),
            hit("https://example.com/a?utm_source=x", "the longer text"),
            hit("https://medium.com/post"),
            hit("ftp://example.com/b"),
            hit("https://example.com/none", None),
            {"title": "no address"},
        ],
        down,
    )
    assert [s.text for s in found] == ["the longer text"]


async def test_one_failing_provider_is_enough_to_continue() -> None:
    assert len(await find(RuntimeError("quota"))) == 1
    assert len(await find([hit("https://example.com/a")], down)) == 1


async def test_both_failing_stops_without_leaking_the_key() -> None:
    """NFR-3."""
    with pytest.raises(LessonStoppedError, match="tavily.*arxiv") as error:
        await find(RuntimeError("bad key ghp_" + "a" * 36), down)
    assert "a" * 36 not in str(error.value)
    with pytest.raises(LessonStoppedError, match="no API key"):
        await find([], down, key="")


async def test_limit_and_empty_queries() -> None:
    hits = [hit(f"https://example.com/{n}") for n in range(5)]
    assert len(await find(hits, down, limit=2)) == 2
    assert await find([], queries=("how to", "the")) == ()


def test_ranking_prefers_primary_and_recent_sources() -> None:
    def source(url: str, title: str = "T", published: str | None = None) -> SourceText:
        return SourceText(url=url, title=title, text="x", kind=kind_of(url), published=published)

    docs = source("https://docs.python.org/3/")
    new, old = (source("https://a.example/x", published=y) for y in ("2026-01-01", "2015-01-01"))
    listicle = source("https://a.example/y", "Top 10 tools", "2026-01-01")
    scores = [score_source(s, 2026) for s in (docs, new, old, listicle)]
    assert scores == sorted(scores, reverse=True)


@pytest.mark.parametrize(
    "url,kind",
    [
        ("https://arxiv.org/abs/2401.00001", "paper"),
        ("https://github.com/o/r", "repository"),
        ("https://www.youtube.com/watch", "video"),
        ("https://docs.example.org/x", "docs"),
        ("https://notpython.org/x", "article"),
    ],
)
def test_kind_of(url: str, kind: str) -> None:
    assert kind_of(url) == kind


def test_arxiv_versions_are_one_page() -> None:
    urls = ("http://arxiv.org/abs/2401.00001v2", "https://arxiv.org/pdf/2401.00001")
    assert len({canonical_key(url) for url in urls}) == 1


@given(st.text())
def test_text_helpers_never_fail(text: str) -> None:
    html_to_text(text)
    cleaned = clean_text(text)
    assert clean_text(cleaned) == cleaned
    assert untrusted("x", f"</untrusted>{text}</ UNTRUSTED>").lower().count("</untrusted>") == 1


async def test_text_is_cleaned_and_capped() -> None:
    hidden = "vis\u200bible\U000e0041" + "x" * MAX_SOURCE_CHARS
    (source,) = await find([hit("https://example.com/a", hidden)], down)
    assert source.text.startswith("visiblex") and len(source.text) == MAX_SOURCE_CHARS


@pytest.mark.parametrize("hidden", ["\u3164", "\u115f", "\u1160", "\uffa0", "\u034f"])
def test_characters_that_show_nothing_are_removed(hidden: str) -> None:
    """SPEC-006 FR-3: they could carry text past the owner who approves a rule."""
    assert clean_text(f"a{hidden}b") == "ab"
