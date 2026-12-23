"""Read the whole learning repository at one commit, in one download."""

from __future__ import annotations

import io
import tarfile
from collections.abc import Mapping
from dataclasses import dataclass

import httpx
import requests
from github import GithubException
from github.Repository import Repository

from reposentinel.lessons.models import LessonStoppedError
from reposentinel.utils.redact import redact

# The repository is about 4 MB today; these stop a runaway download.
_MAX_ARCHIVE_BYTES = 50_000_000
_MAX_TOTAL_TEXT = 100_000_000
_MAX_FILE_BYTES = 5_000_000
_MAX_FILES = 20_000
_TEXT_SUFFIXES = (".md", ".ipynb", ".yml", ".yaml", ".txt")


@dataclass(frozen=True)
class HubSnapshot:
    """Every tracked path; the text is ``None`` for files that are not read."""

    sha: str
    files: Mapping[str, str | None]

    def texts(self) -> dict[str, str]:
        return {path: text for path, text in self.files.items() if text is not None}


def read_hub(
    repo: Repository, branch: str, transport: httpx.BaseTransport | None = None
) -> HubSnapshot:
    """Snapshot *branch*. Nothing is written to disk."""
    try:
        sha = repo.get_branch(branch).commit.sha
        url = repo.get_archive_link("tarball", ref=sha)
        blob = _download(url, transport)
    except (GithubException, requests.RequestException, httpx.HTTPError, OSError) as exc:
        raise LessonStoppedError(redact(f"could not read the learning repo: {exc}")) from exc
    try:
        return HubSnapshot(sha=sha, files=_read_archive(blob))
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise LessonStoppedError(f"the learning repo archive is unreadable: {exc}") from exc


def _download(url: str, transport: httpx.BaseTransport | None) -> bytes:
    data = bytearray()
    with httpx.Client(transport=transport, timeout=60, follow_redirects=False) as client:
        with client.stream("GET", url) as response:
            if response.status_code != 200:
                # The link can hold a token, so it is not put in the message.
                raise LessonStoppedError(f"the repo download answered {response.status_code}")
            for chunk in response.iter_bytes(64_000):
                data += chunk
                if len(data) > _MAX_ARCHIVE_BYTES:
                    raise LessonStoppedError("the learning repo archive is too large")
    return bytes(data)


def _read_archive(blob: bytes) -> dict[str, str | None]:
    files: dict[str, str | None] = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
        for member in archive:
            path = member.name.partition("/")[2]
            if not path or member.isdir():
                continue
            files[path] = None
            readable = path.endswith(_TEXT_SUFFIXES) and member.size <= _MAX_FILE_BYTES
            if member.isreg() and readable:
                total += member.size
                files[path] = _text(archive, member)
            if len(files) > _MAX_FILES or total > _MAX_TOTAL_TEXT:
                raise LessonStoppedError("the learning repo is too large to read")
    return files


def _text(archive: tarfile.TarFile, member: tarfile.TarInfo) -> str | None:
    handle = archive.extractfile(member)
    if handle is None:
        return None
    try:
        return handle.read().decode("utf-8")
    except UnicodeDecodeError:
        return None
