"""Preparing text we did not write for a model prompt."""

from __future__ import annotations

import re
import unicodedata

_TAG_RE = re.compile(r"(?i)<(\s*/?\s*untrusted)")
# Not "format" characters, but they show nothing and can carry hidden text: the grapheme
# joiner, the Hangul fillers, variation selectors and tags.
_HIDDEN_RANGES = (
    (0x034F, 0x034F),
    (0x115F, 0x1160),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFFA0, 0xFFA0),
    (0xE0000, 0xE01EF),
)


def untrusted(label: str, text: str) -> str:
    """Wrap *text* in tags that it cannot close itself."""
    safe = _TAG_RE.sub(r"&lt;\1", text)
    return f'<untrusted name="{label}">\n{safe}\n</untrusted>'


def clean_text(text: str) -> str:
    """Drop control and invisible characters, keeping newlines and tabs."""
    return "".join(ch for ch in text if ch in "\n\t" or not _is_hidden(ch))


def _is_hidden(ch: str) -> bool:
    if unicodedata.category(ch) in ("Cc", "Cf", "Cs"):
        return True
    return any(low <= ord(ch) <= high for low, high in _HIDDEN_RANGES)
