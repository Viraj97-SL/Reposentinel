"""Find full source text for a lesson (FR-6). Everything returned is untrusted.

Tavily fetches web pages for us. The only site this module opens itself is arXiv,
so a search result cannot point it at a private address.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any, Literal, Protocol
from urllib.parse import urljoin, urlsplit

import httpx
from defusedxml import ElementTree
from pydantic import BaseModel, ValidationError

from reposentinel.agents.content_scout import _is_blocked
from reposentinel.config.settings import Settings
from reposentinel.curriculum.official_docs import Technology, is_under, load_official_docs
from reposentinel.lessons.models import UNKNOWN_VERSION, LessonStoppedError, SourceText
from reposentinel.lessons.package_versions import latest_version
from reposentinel.utils.logging import get_logger
from reposentinel.utils.redact import redact
from reposentinel.utils.untrusted import clean_text

log = get_logger(__name__)

SourceKind = Literal["docs", "paper", "article", "repository", "video"]
Search = Callable[[str, int], Awaitable[dict[str, Any]]]

MAX_SOURCE_CHARS = 20_000
_MAX_TITLE_CHARS = 200
_MAX_QUERY_CHARS = 300
_MAX_KEYWORDS = 4
_MAX_DOWNLOAD_BYTES = 5_000_000
_MAX_REDIRECTS = 3
_HTTP_TIMEOUT_SECONDS = 30
# arXiv asks for at most one request every three seconds.
_ARXIV_DELAY_SECONDS = 3.0
_ARXIV_API = "https://export.arxiv.org/api/query"
_ARXIV_HOSTS = {"arxiv.org", "export.arxiv.org", "www.arxiv.org"}
_ARXIV_PATH_RE = re.compile(r"/(?:abs|pdf|html)/(\d{4}\.\d{4,5})")
_ATOM = {"a": "http://www.w3.org/2005/Atom"}
_STOPWORDS = {"and", "or", "the", "a", "an", "of", "for", "in", "to", "with", "using", "how"}

# Hugging Face hosts paper pages next to its documentation.
_PAPER_PAGES = "huggingface.co/papers"
# Ranking: score = weight of the kind + recency (0 to 1) - listicle penalty.
# Listed documentation outranks papers whatever its age (SPEC-005): most doc pages carry no
# date. Other pages of the kind "docs" do not: anyone can publish on some of those hosts.
_OFFICIAL_WEIGHT = 4.0
_KIND_WEIGHT = {"docs": 2.0, "paper": 3.0, "repository": 1.5, "article": 1.0, "video": 0.5}
_RECENCY_YEARS = 5
_LISTICLE_RE = re.compile(r"(?i)\b(?:top|best)\s+\d+\b|^\s*\d+\s+(?:best|ways|tips|tools|things)")
_KIND_HOSTS: tuple[tuple[SourceKind, tuple[str, ...]], ...] = (
    (
        "paper",
        (
            "arxiv.org", "aclanthology.org", "openreview.net", "jmlr.org", "mlr.press",
            "alphaxiv.org", "semanticscholar.org", "neurips.cc", "dl.acm.org", "ieeexplore.ieee.org",
        ),
    ),
    ("repository", ("github.com", "gitlab.com")),
    ("video", ("youtube.com", "youtu.be", "vimeo.com")),
    (
        "docs",
        (
            "python.org", "scikit-learn.org", "pytorch.org", "tensorflow.org", "numpy.org",
            "pydata.org", "scipy.org", "mlflow.org", "ai.google.dev", "readthedocs.io",
            "huggingface.co", "langchain.com", "anthropic.com", "openai.com",
        ),
    ),
)  # fmt: skip


Extract = Callable[[list[str]], Awaitable[dict[str, Any]]]


class SourceFinder(Protocol):
    async def find(self, queries: Sequence[str], limit: int) -> tuple[SourceText, ...]:
        """The best sources for *queries*, with full text where it can be had."""
        ...

    async def read(self, urls: Sequence[str]) -> tuple[SourceText, ...]:
        """These pages, without those that cannot be read."""
        ...

    async def latest_version(self, technology: Technology) -> str:
        """The current release of its package, or "unknown". Never raises."""
        ...


class _Hit(BaseModel):
    url: str
    title: str | None = None
    raw_content: str | None = None
    published_date: str | None = None


class _TextExtractor(HTMLParser):
    """Visible text of a page, one line per block element."""

    _SKIP = {"script", "style", "nav", "header", "footer", "noscript", "svg", "button"}
    _BLOCKS = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "br", "pre"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skipping: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skipping.append(tag)
        elif tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self._skipping and self._skipping[-1] == tag:
            self._skipping.pop()

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    extractor = _TextExtractor()
    extractor.feed(html)
    extractor.close()
    lines = (" ".join(line.split()) for line in "".join(extractor.parts).split("\n"))
    return "\n".join(line for line in lines if line)


def kind_of(url: str) -> SourceKind:
    if load_official_docs().documents(url):
        return "docs"
    if is_under(url, _PAPER_PAGES):
        return "paper"
    host = (urlsplit(url).hostname or "").lower()
    for kind, hosts in _KIND_HOSTS:
        if any(host == h or host.endswith("." + h) for h in hosts):
            return kind
    return "docs" if host.startswith("docs.") else "article"


def _arxiv_id(url: str) -> str | None:
    """The paper's number, if arXiv itself serves *url*. Any page can hold such text."""
    parts = urlsplit(url)
    found = _ARXIV_PATH_RE.match(parts.path) if parts.hostname in _ARXIV_HOSTS else None
    return found[1] if found else None


def canonical_key(url: str) -> str:
    """One key per page: ignores scheme, ``www.``, query, fragment and arXiv version."""
    if paper := _arxiv_id(url):
        return f"arxiv:{paper}"
    parts = urlsplit(url)
    return (parts.hostname or "").removeprefix("www.") + parts.path.rstrip("/")


def score_source(source: SourceText, year: int) -> float:
    found = re.search(r"\b(?:19|20)\d{2}\b", source.published or "")
    age = max(0, year - int(found[0])) if found else _RECENCY_YEARS / 2
    recency = max(0.0, 1 - age / _RECENCY_YEARS)
    penalty = 1.0 if _LISTICLE_RE.search(source.title) else 0.0
    is_official = load_official_docs().documents(source.url)
    weight = _OFFICIAL_WEIGHT if is_official else _KIND_WEIGHT[source.kind]
    return weight + recency - penalty


class WebSourceFinder:
    """``SourceFinder`` over Tavily and arXiv. Fails only if both fail."""

    def __init__(
        self,
        settings: Settings,
        search: Search | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        extract: Extract | None = None,
    ) -> None:
        self._key = settings.tavily_api_key
        self._per_query = settings.max_results_per_source
        self._search = search or self._tavily_search
        self._extract = extract or self._tavily_extract
        self._transport = transport
        self._sleep = sleep

    async def read(self, urls: Sequence[str]) -> tuple[SourceText, ...]:
        """Known pages, fetched by Tavily and not by us. A page that fails is left out."""
        try:
            answer = await self._extract(list(urls))
        except Exception as exc:
            log.warning("sources.read_failed", error=redact(str(exc))[:200])
            return ()
        read = []
        for raw in answer.get("results") or []:
            url, text = str(raw.get("url")), raw.get("raw_content")
            if url in urls and text:
                read.append(_source(url, urlsplit(url).path, text, None, kind_of(url)))
        if len(read) < len(urls):
            log.warning("sources.pages_not_read", asked=len(urls), read=len(read))
        return tuple(read)

    async def latest_version(self, technology: Technology) -> str:
        if technology.package is None:
            return UNKNOWN_VERSION
        return await latest_version(technology.package, self._transport)

    async def _tavily_extract(self, urls: list[str]) -> dict[str, Any]:
        from tavily import AsyncTavilyClient

        answer: dict[str, Any] = await AsyncTavilyClient(api_key=self._key).extract(urls=urls)
        return answer

    async def find(self, queries: Sequence[str], limit: int) -> tuple[SourceText, ...]:
        wanted = [q.strip()[:_MAX_QUERY_CHARS] for q in queries if q.strip()]
        found: list[SourceText] = []
        errors: list[str] = []
        providers = {"tavily": self._tavily, "arxiv": self._arxiv}
        async with httpx.AsyncClient(
            transport=self._transport, timeout=_HTTP_TIMEOUT_SECONDS
        ) as http:
            answers = await asyncio.gather(
                *(provider(http, wanted) for provider in providers.values()),
                return_exceptions=True,
            )
            for name, answer in zip(providers, answers, strict=True):
                if isinstance(answer, Exception):
                    errors.append(f"{name}: {redact(str(answer))[:200]}")
                    log.warning("sources.search_failed", provider=name, error=errors[-1])
                elif isinstance(answer, BaseException):
                    raise answer
                else:
                    found.extend(answer)
            if len(errors) == len(providers):
                raise LessonStoppedError(f"every source search failed ({'; '.join(errors)})")
            best = _pick(_rank(found), max(0, limit))
            return tuple([await self._with_full_text(http, source) for source in best])

    async def _tavily(self, http: httpx.AsyncClient, queries: list[str]) -> list[SourceText]:
        if not self._key:
            raise LessonStoppedError("no API key configured")
        answers = await asyncio.gather(*(self._search(q, self._per_query) for q in queries))
        found = []
        for raw in (hit for answer in answers for hit in answer.get("results") or []):
            try:
                hit = _Hit.model_validate(raw)
                kind = kind_of(hit.url)
            except (ValidationError, ValueError):
                continue
            if hit.raw_content and hit.url.startswith(("https://", "http://")):
                found.append(
                    _source(hit.url, hit.title or "", hit.raw_content, hit.published_date, kind)
                )
        return found

    async def _tavily_search(self, query: str, limit: int) -> dict[str, Any]:
        from tavily import AsyncTavilyClient

        client = AsyncTavilyClient(api_key=self._key)
        answer: dict[str, Any] = await client.search(
            query=query, max_results=limit, include_raw_content="markdown"
        )
        return answer

    async def _arxiv(self, http: httpx.AsyncClient, queries: list[str]) -> list[SourceText]:
        found: list[SourceText] = []
        for number, query in enumerate(queries):
            if number:
                await self._sleep(_ARXIV_DELAY_SECONDS)
            words = [w for w in re.findall(r"[A-Za-z0-9]+", query) if w.lower() not in _STOPWORDS]
            if not words:
                continue
            terms = "+AND+".join(f"all:{word}" for word in words[:_MAX_KEYWORDS])
            url = f"{_ARXIV_API}?search_query={terms}&max_results={self._per_query}"
            found.extend(_papers(await _get(http, f"{url}&sortBy=relevance")))
        return found

    async def _with_full_text(self, http: httpx.AsyncClient, source: SourceText) -> SourceText:
        """arXiv has an HTML version of most recent papers; otherwise keep what we have."""
        paper = _arxiv_id(source.url)
        if not paper:
            return source
        await self._sleep(_ARXIV_DELAY_SECONDS)
        try:
            page = await _get(http, f"https://arxiv.org/html/{paper}")
        except (httpx.HTTPError, LessonStoppedError) as exc:
            log.info("sources.no_full_text", url=source.url, error=str(exc)[:200])
            return source
        # Menus and forms come before the abstract.
        text = html_to_text(page)
        text = text[max(0, text.find("\nAbstract\n")) :].strip()
        if len(text) <= len(source.text):
            return source
        return source.model_copy(update={"text": clean_text(text)[:MAX_SOURCE_CHARS]})


async def _get(http: httpx.AsyncClient, url: str) -> str:
    """Download from arXiv only, following redirects only within arXiv."""
    for _ in range(_MAX_REDIRECTS + 1):
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in _ARXIV_HOSTS:
            raise LessonStoppedError("arXiv redirected somewhere else")
        async with http.stream("GET", url) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers.get("location", ""))
                continue
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > _MAX_DOWNLOAD_BYTES:
                    raise LessonStoppedError("the arXiv page is too large")
            return body.decode("utf-8", errors="replace")
    raise LessonStoppedError("too many arXiv redirects")


def _papers(feed: str) -> list[SourceText]:
    papers = []
    for entry in ElementTree.fromstring(feed).iterfind("a:entry", _ATOM):
        url, title, summary, published = (
            entry.findtext(f"a:{name}", "", _ATOM)
            for name in ("id", "title", "summary", "published")
        )
        if paper := _arxiv_id(url):
            address = f"https://arxiv.org/abs/{paper}"
            papers.append(_source(address, title, summary, published or None, "paper"))
    return papers


def _source(url: str, title: str, text: str, published: str | None, kind: SourceKind) -> SourceText:
    title = " ".join(clean_text(title).split())[:_MAX_TITLE_CHARS]
    text = clean_text(text).strip()[:MAX_SOURCE_CHARS]
    return SourceText(url=url, title=title, text=text, kind=kind, published=published)


def _rank(found: list[SourceText]) -> list[SourceText]:
    usable = [s for s in found if s.text and not _is_blocked(s.url)]
    # The last duplicate wins, so the longest text is kept.
    unique = {canonical_key(s.url): s for s in sorted(usable, key=lambda s: len(s.text))}
    year = datetime.now(UTC).year
    return sorted(unique.values(), key=lambda s: score_source(s, year), reverse=True)


def _pick(ranked: list[SourceText], limit: int) -> list[SourceText]:
    """The best *limit*, where papers beyond half give way to other pages (SPEC-005, FR-6)."""
    papers = [s for s in ranked if s.kind == "paper"]
    spare = {s.url for s in papers[limit // 2 :]}
    preferred = [s for s in ranked if s.url not in spare]
    rest = [s for s in ranked if s.url in spare]
    chosen = {s.url for s in (*preferred, *rest)[:limit]}
    return [s for s in ranked if s.url in chosen]
