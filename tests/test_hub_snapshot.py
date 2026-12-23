"""Reading the learning repository in one download."""

from __future__ import annotations

import io
import tarfile
from unittest.mock import MagicMock

import httpx
import pytest
from github import GithubException

from reposentinel.lessons import hub
from reposentinel.lessons.hub import read_hub
from reposentinel.lessons.models import LessonStoppedError


def _archive(files: dict[str, bytes], link: bool = False) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(f"owner-repo-abc/{name}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        if link:
            info = tarfile.TarInfo("owner-repo-abc/evil.md")
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            archive.addfile(info)
    return out.getvalue()


def _repo() -> MagicMock:
    repo = MagicMock()
    repo.get_branch.return_value.commit.sha = "abc"
    repo.get_archive_link.return_value = "https://codeload.github.com/x?token=secret-value"
    return repo


def _serve(status: int, body: bytes = b"") -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(status, content=body))


def test_snapshot_lists_every_path_and_reads_text_only():
    """AC-1: every tracked path is known, at one commit."""
    blob = _archive({"a/b.md": "# é".encode(), "img.png": b"\x89PNG", "bad.md": b"\xff\xfe"}, True)
    repo = _repo()
    snapshot = read_hub(repo, "master", _serve(200, blob))
    assert snapshot.sha == "abc"
    assert snapshot.files == {"a/b.md": "# é", "img.png": None, "bad.md": None, "evil.md": None}
    assert snapshot.texts() == {"a/b.md": "# é"}
    repo.get_archive_link.assert_called_once_with("tarball", ref="abc")


def test_failed_download_stops_without_leaking_the_link():
    with pytest.raises(LessonStoppedError, match="404") as caught:
        read_hub(_repo(), "master", _serve(404))
    assert "secret-value" not in str(caught.value)


def test_github_error_and_broken_archive_stop_the_lesson():
    """AC-16: the real cause is reported."""
    repo = _repo()
    repo.get_branch.side_effect = GithubException(500, "down", {})
    with pytest.raises(LessonStoppedError, match="could not read"):
        read_hub(repo, "master")
    with pytest.raises(LessonStoppedError, match="unreadable"):
        read_hub(_repo(), "master", _serve(200, b"not an archive"))


@pytest.mark.parametrize("limit", ["_MAX_ARCHIVE_BYTES", "_MAX_FILES", "_MAX_TOTAL_TEXT"])
def test_size_limits(monkeypatch, limit):
    monkeypatch.setattr(hub, limit, 1)
    blob = _archive({"a.md": b"hello", "b.md": b"hello"})
    with pytest.raises(LessonStoppedError, match="too large"):
        read_hub(_repo(), "master", _serve(200, blob))
