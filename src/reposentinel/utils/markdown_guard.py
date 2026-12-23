"""Parser-based check of what generated Markdown will actually render.

``content_safety`` cleans text with regexes, which keeps edits small but can
disagree with a real Markdown parser about what is code, a link or HTML
(``[x](https&#58;//evil)``, stray fences, ``<img alt="<" src=...>``). This
module has the last word: it parses the result and blanks any block that still
renders a link, image or HTML element that is not allowed.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator

from markdown_it import MarkdownIt
from markdown_it.token import Token


class _PermissiveParser(MarkdownIt):
    """Reports every destination instead of hiding "unsafe" ones as text."""

    def validateLink(self, url: str) -> bool:  # noqa: N802 -- library's name
        return True


_PARSER = _PermissiveParser("commonmark").enable(["table", "strikethrough"])

# GitHub turns bare URLs in text into links.
_TEXT_URL_RE = re.compile(r"(?i)(?:https?://|www\.)[^\s<]+")
_TRAILING_PUNCTUATION = "?!.,:;*_~'\")]}"
# "https:", "javascript:", and "//host" in any slash style. The rest is relative.
_EXTERNAL_RE = re.compile(r"(?i)^(?:[a-z][a-z0-9+.-]*:|(?:[/\\]|%5c){2})")
# GitHub renders these fenced blocks as live diagrams, which can carry links.
_RENDERED_FENCES = {"mermaid", "geojson", "topojson"}

_Violations = Iterator[tuple[tuple[int, int], str]]


def canonical_url(url: str) -> str:
    url = url.strip()
    if url.lower().startswith("www."):
        url = f"https://{url}"
    return _PARSER.normalizeLink(url).rstrip(f"/{_TRAILING_PUNCTUATION}")


def is_external(url: str) -> bool:
    return bool(_EXTERNAL_RE.match(url.strip()))


def _html_is_known(html: str, existing_lines: set[str]) -> bool:
    return all(
        line.strip() in existing_lines or not re.search(r"[<>=]", line)
        for line in html.splitlines()
    )


def _bad_text_urls(text: str, is_allowed: Callable[[str], bool]) -> Iterator[str]:
    return (url for url in _TEXT_URL_RE.findall(text) if not is_allowed(url))


def _inline_violations(
    children: list[Token], is_allowed: Callable[[str], bool], existing: str
) -> Iterator[str]:
    text = ""
    for child in children:
        if child.type in ("text", "text_special"):
            text += child.content
            continue
        yield from _bad_text_urls(text, is_allowed)
        text = ""
        if child.type == "html_inline" and child.content not in existing:
            yield child.content
        target = child.attrGet("href") or child.attrGet("src")
        if target and not is_allowed(str(target)):
            yield str(target)
        if child.type == "image":
            yield from _inline_violations(child.children or [], is_allowed, existing)
    yield from _bad_text_urls(text, is_allowed)


def _violations(content: str, is_allowed: Callable[[str], bool], existing: str) -> _Violations:
    existing_lines = {line.strip() for line in existing.splitlines()}
    last_map = (0, 0)
    for token in _PARSER.parse(content):
        if token.map:
            last_map = (token.map[0], token.map[1])
        if token.type == "inline":
            for problem in _inline_violations(token.children or [], is_allowed, existing):
                yield last_map, problem
        elif token.type == "html_block" and not _html_is_known(token.content, existing_lines):
            yield last_map, token.content.strip()[:100]
        elif token.type == "fence" and token.info.strip().lower().split(" ")[0] in _RENDERED_FENCES:
            for url in _bad_text_urls(token.content, is_allowed):
                yield last_map, url


def blank_disallowed_blocks(
    content: str, allowed_urls: set[str], existing: str = ""
) -> tuple[str, list[str]]:
    """Blank every block that renders something disallowed. Returns (clean, removed).

    Blanking can change how the rest parses, so repeat until nothing is left.
    Raises ``ValueError`` rather than returning content it could not clean.
    """
    allowed = {canonical_url(url) for url in allowed_urls}

    def is_allowed(url: str) -> bool:
        if not is_external(url) and not url.lower().startswith("www."):
            return True
        return canonical_url(url) in allowed

    removed: list[str] = []
    while found := list(_violations(content, is_allowed, existing)):
        # The parser treats CRLF and CR as line ends too; match its numbering.
        lines = re.split(r"\r\n|\r|\n", content)
        blanked = {i for (start, end), _ in found for i in range(start, end)}
        if not any(lines[i].strip() for i in blanked if i < len(lines)):
            raise ValueError("generated Markdown contains links or HTML that could not be removed")
        removed.extend(problem for _, problem in found)
        content = "\n".join("" if i in blanked else line for i, line in enumerate(lines))
    return content, removed


def rendered_urls(content: str) -> set[str]:
    """Every external URL a reader of *content* could click or load."""
    found: set[str] = set()

    def record(url: str) -> bool:
        if is_external(url) or url.lower().startswith("www."):
            found.add(url)
        return True

    # With a predicate that allows everything, the walk just reports to us.
    for _ in _violations(content, record, content):
        pass
    return found
