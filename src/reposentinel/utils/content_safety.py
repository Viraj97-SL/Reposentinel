"""Deterministic guards on LLM-written content and paths.

Search results are untrusted input: anyone can publish a page, video or repo
whose title/description carries instructions for the model. Prompting alone
cannot stop that, so whatever the model is talked into writing is constrained
here, in plain code, before it can reach the target repository.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import PurePosixPath

from reposentinel.utils.markdown_guard import (
    blank_disallowed_blocks,
    canonical_url,
    is_external,
    rendered_urls,
)

# URLs may hold one level of balanced parentheses: .../wiki/Bias_(statistics)
_TARGET = r"(?:[^\s()<>]|\([^\s()<>]*\))+"
_BARE = r"(?:[^\s()<>\]\"'`]|\([^\s()<>]*\))+"
_MD_LINK_RE = re.compile(rf"(!?)\[([^\]]*)\]\(\s*<?({_TARGET})>?(?:\s+[\"'][^)]*[\"'])?\s*\)")
# Any remaining "](target": catches outer links around images, [![x](ok)](bad).
_LINK_TARGET_RE = re.compile(rf"\]\(\s*<?({_TARGET})")
# GitHub autolinks bare URLs, including scheme-less "www." ones.
_BARE_URL_RE = re.compile(rf"(?i)(?<!\]\()(?<![<\w\"'=/.])(?:https?://|www\.){_BARE}")
_ANGLE_URL_RE = re.compile(r"<((?:https?|javascript|data|vbscript):[^>\s]+)>", re.IGNORECASE)
_REF_DEF_RE = re.compile(r"^[ ]{0,3}\[[^\]]+\]:[ \t]*<?(\S+?)>?(?:[ \t]+.*)?$", re.MULTILINE)
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?(?:-->|\Z)")
_HTML_BLOCK_RE = re.compile(
    r"<(script|style|iframe|object|embed|form|svg)\b[\s\S]*?(?:</\1\s*>|\Z)", re.IGNORECASE
)
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9-]*(?:\s[^<>]*)?/?>")
_CODE_RE = re.compile(r"((?<![\\`])```[\s\S]*?```|(?<![\\`])`[^`\n]+`)")
# Zero-width / bidi control characters used to hide text from human reviewers.
_INVISIBLE_RE = re.compile(
    "[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]"
)

_SEGMENT_RE = re.compile(r"[^a-z0-9]+")
_MAX_PATH_LENGTH = 200


def extract_urls(text: str) -> set[str]:
    """Every http(s) URL in *text* (used to allow links a file already had)."""
    return {m.rstrip(".,;") for m in re.findall(rf"(?i)https?://{_BARE}", text)}


def sanitise_markdown(
    content: str, allowed_urls: Iterable[str], existing: str = ""
) -> tuple[str, list[str]]:
    """Strip active HTML, hidden text and any link not in *allowed_urls*.

    Code blocks are left untouched: they render inertly, and example URLs in
    them are legitimate. HTML already in *existing* (the file being updated) was
    put there by the repo owner and is kept, as are its links. Returns
    ``(clean, removed)``.
    """
    permitted = {*allowed_urls, *extract_urls(existing), *rendered_urls(existing)}
    allowed = {canonical_url(u) for u in permitted}
    removed: list[str] = []

    def is_allowed(url: str) -> bool:
        # Relative links and #anchors stay inside the target repo.
        if not is_external(url) and not url.lower().startswith("www."):
            return True
        if canonical_url(url) in allowed:
            return True
        removed.append(url)
        return False

    def link(match: re.Match[str]) -> str:
        return match.group(0) if is_allowed(match.group(3)) else match.group(2)

    def keep_if_existing(match: re.Match[str]) -> str:
        return match.group(0) if match.group(0) in existing else ""

    def clean(text: str) -> str:
        text = _HTML_COMMENT_RE.sub(keep_if_existing, text)
        text = _HTML_BLOCK_RE.sub(keep_if_existing, text)
        text = _ANGLE_URL_RE.sub(lambda m: m.group(0) if is_allowed(m.group(1)) else "", text)
        text = _HTML_TAG_RE.sub(keep_if_existing, text)
        text = _REF_DEF_RE.sub(lambda m: m.group(0) if is_allowed(m.group(1)) else "", text)
        text = _MD_LINK_RE.sub(link, text)
        text = _LINK_TARGET_RE.sub(lambda m: m.group(0) if is_allowed(m.group(1)) else "](#", text)
        return _BARE_URL_RE.sub(lambda m: m.group(0) if is_allowed(m.group(0)) else "", text)

    parts = _CODE_RE.split(_INVISIBLE_RE.sub("", content))
    cleaned = "".join(part if i % 2 else clean(part) for i, part in enumerate(parts))
    # The regexes above keep edits small; the parser decides what is safe.
    cleaned, blocked = blank_disallowed_blocks(cleaned, permitted, existing)
    return cleaned, removed + blocked


def slugify(name: str) -> str:
    """Turn free text into one safe path segment (``RAG (Retrieval…)`` -> ``rag_retrieval``)."""
    return _SEGMENT_RE.sub("_", name.lower().replace("&", " and ")).strip("_")


def is_safe_target_path(path: str) -> bool:
    """Only relative, non-hidden Markdown files may ever be written.

    This is what stops generated output from touching ``.github/workflows``,
    source code, or anything outside the repository.
    """
    if not path or len(path) > _MAX_PATH_LENGTH or "\\" in path or path.startswith("/"):
        return False
    if any(ord(ch) < 32 for ch in path):
        return False
    raw_segments = path.split("/")
    if any(seg in ("", ".", "..") or seg.startswith(".") for seg in raw_segments):
        return False
    return PurePosixPath(path).suffix.lower() == ".md"
