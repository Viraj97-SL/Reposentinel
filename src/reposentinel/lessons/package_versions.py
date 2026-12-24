"""The current release of a package, from PyPI's JSON API (SPEC-005, FR-5).

The package name comes from ``official_docs.yaml`` only, never from a model or a page.
"""

from __future__ import annotations

import asyncio
import json

import httpx
from pydantic import BaseModel, Field, ValidationError

from reposentinel.lessons.models import UNKNOWN_VERSION
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

_PYPI = "https://pypi.org/pypi"
_TIMEOUT_SECONDS = 20
# The answer lists every file of every release: 6 MB for SQLAlchemy in 2026.
_MAX_BYTES = 20_000_000


class _Info(BaseModel):
    version: str = Field(pattern=r"^[0-9][0-9A-Za-z.!+-]{0,40}$")


class _Project(BaseModel):
    info: _Info


async def latest_version(package: str, transport: httpx.AsyncBaseTransport | None = None) -> str:
    """The version, or "unknown" with a logged reason. A lesson never stops here."""
    try:
        async with asyncio.timeout(_TIMEOUT_SECONDS):
            body = await _download(f"{_PYPI}/{package}/json", transport)
        return _Project.model_validate(json.loads(body)).info.version
    except ValidationError:
        # Its text would repeat what the server sent.
        reason = "the answer has no usable version"
    except (httpx.HTTPError, TimeoutError, ValueError, RecursionError) as exc:
        reason = f"{type(exc).__name__}: {exc}"[:200]
    log.warning("package_versions.unknown", package=package, reason=reason)
    return UNKNOWN_VERSION


async def _download(url: str, transport: httpx.AsyncBaseTransport | None) -> bytes:
    """No redirect is followed: a listed name is already in the form PyPI serves."""
    async with (
        httpx.AsyncClient(
            transport=transport, timeout=_TIMEOUT_SECONDS, follow_redirects=False
        ) as http,
        http.stream("GET", url) as response,
    ):
        if response.status_code != httpx.codes.OK:
            raise ValueError(f"PyPI answered {response.status_code}")
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > _MAX_BYTES:
                raise ValueError("the answer is too large")
        return bytes(body)
