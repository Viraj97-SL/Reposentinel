"""Which technologies a lesson teaches, and where they are documented (SPEC-005, FR-3 and FR-4).

Plain code and a hand-kept file. A model may name a technology from the list; it can
never add one, or say which page or host is official.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date
from functools import cached_property, lru_cache
from itertools import zip_longest
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml
from pydantic import Field, ValidationError, model_validator

from reposentinel.curriculum.models import Frozen, PlacedOrder, PlacementError

_CONFIG = Path(__file__).parent.parent / "config" / "official_docs.yaml"
_HOST = r"^[a-z0-9-]+(\.[a-z0-9-]+)+(/[A-Za-z0-9._-]+)*$"
# The normalised form, which PyPI serves without a redirect.
_PACKAGE = r"^[a-z0-9]+(-[a-z0-9]+)*$"
_MAX_NAME_CHARS = 60
# Characters that browsers and Python read differently in an address.
_AMBIGUOUS = re.compile(r"[\\\s\x00-\x1f\x7f]")
# Anyone can publish on these, so only a path on them can be official.
_SHARED_HOSTS = ("github.com", "gitlab.com", "github.io", "huggingface.co", "readthedocs.io")

# Parts of a project's own address where anyone can write.
_FORUMS = {"forum", "forums", "community", "discuss", "discussions"}
# What only the project can write in its repository. A commit's address can show a fork's.
_REPOSITORY_PAGES = re.compile(r"(?:wiki(?:/.*)?|(?:blob|tree)/(?:main|master)(?:/.*)?)?")


class OfficialDocsError(ValueError):
    """The list of official documentation cannot be trusted."""


def is_under(url: str, place: str) -> bool:
    """Whether *url* is on *place*: a host, a true subdomain of it, or below ``host/path``."""
    if _AMBIGUOUS.search(url):
        return False
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return False
    if parts.username is not None or port not in (None, 80, 443):
        return False
    place_host, _, folder = place.partition("/")
    if host != place_host and not host.endswith(f".{place_host}"):
        return False
    segments = parts.path.lower().replace("%2e", ".").split("/")
    if ".." in segments:
        return False
    return not folder or f"{parts.path}/".startswith(f"/{folder}/")


def _is_written_by_project(url: str, place: str) -> bool:
    """Whether only the project can publish *url*, which is under *place* (SPEC-005, AC-6).

    A subdomain is not enough: ``discuss.`` and ``discourse.`` are open to everyone.
    """
    parts = urlsplit(url)
    host, _, folder = place.partition("/")
    if (parts.hostname or "").lower() not in (host, f"www.{host}"):
        return False
    path = unquote(parts.path)
    if host == "github.com":
        return bool(_REPOSITORY_PAGES.fullmatch(path.removeprefix(f"/{folder}").strip("/")))
    return _FORUMS.isdisjoint(path.lower().split("/"))


class Technology(Frozen):
    name: str = Field(min_length=2, max_length=_MAX_NAME_CHARS)
    aliases: tuple[str, ...] = ()
    hosts: tuple[str, ...] = Field(min_length=1)
    pages: tuple[str, ...] = Field(min_length=1, max_length=2)
    package: str | None = Field(default=None, pattern=_PACKAGE)
    checked: date
    # False for a name that titles use without teaching it, as in "Sorting in Python".
    in_titles: bool = True

    @model_validator(mode="after")
    def _pages_are_on_the_hosts(self) -> Technology:
        for host in self.hosts:
            if not re.match(_HOST, host):
                raise ValueError(f"{host!r} is not a host, or a host and a path")
            if host in _SHARED_HOSTS:
                raise ValueError(f"{host} is shared, so it needs a path or a subdomain")
        for page in self.pages:
            if not self.is_official(page):
                raise ValueError(f"{page} is not https on one of its hosts")
        return self

    @property
    def names(self) -> tuple[str, ...]:
        return (self.name, *self.aliases)

    def is_official(self, url: str) -> bool:
        return url.startswith("https://") and any(
            is_under(url, host) and _is_written_by_project(url, host) for host in self.hosts
        )


class OfficialDocs(Frozen):
    technologies: tuple[Technology, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _names_are_unique(self) -> OfficialDocs:
        keys = [_key(name) for item in self.technologies for name in item.names]
        if repeated := sorted({key for key in keys if keys.count(key) > 1}):
            raise ValueError(f"name used twice: {', '.join(repeated)}")
        return self

    @cached_property
    def _by_name(self) -> dict[str, Technology]:
        return {_key(name): item for item in self.technologies for name in item.names}

    @cached_property
    def _pattern(self) -> re.Pattern[str]:
        """Longest first, so that "GitHub Actions" is never read as a shorter name."""
        names = [name for name, item in self._by_name.items() if item.in_titles]
        names.sort(key=len, reverse=True)
        words = "|".join(r"[\s_-]+".join(map(re.escape, name.split())) for name in names)
        return re.compile(rf"(?<![^\W_])(?:{words})(?![^\W_])", re.IGNORECASE)

    def get(self, name: str) -> Technology | None:
        return self._by_name.get(_key(name))

    def named_in(self, text: str) -> tuple[Technology, ...]:
        """Every listed technology that *text* names as whole words, in order."""
        found = (self.get(match[0]) for match in self._pattern.finditer(text))
        return _unique(item for item in found if item is not None)

    def documents(self, url: str) -> bool:
        return any(item.is_official(url) for item in self.technologies)

    def taught(self, title: str, listed: Iterable[str]) -> tuple[Technology, ...]:
        """The *listed* technologies and those the title names. Raises ``PlacementError``."""
        found = []
        for name in listed:
            technology = self.get(name)
            if technology is None:
                raise PlacementError(
                    f"the technology {name[:_MAX_NAME_CHARS]!r} has no listed documentation"
                )
            found.append(technology)
        return _unique((*found, *self.named_in(title)))


def _key(name: str) -> str:
    return " ".join(re.split(r"[\s_-]+", name.strip().casefold()))


def _unique(items: Iterable[Technology]) -> tuple[Technology, ...]:
    return tuple({item.name: item for item in items}.values())


@lru_cache(maxsize=4)
def load_official_docs(path: Path = _CONFIG) -> OfficialDocs:
    """Read ``official_docs.yaml``. Any bad entry fails the whole load."""
    try:
        return OfficialDocs.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError) as exc:
        raise OfficialDocsError(f"cannot use {path.name}: {exc}") from exc


def technologies_of(placed: PlacedOrder) -> tuple[Technology, ...]:
    return load_official_docs().taught(placed.order.title, placed.order.technologies)


def with_official_docs(placed: PlacedOrder) -> PlacedOrder:
    """Name every technology the order teaches, and read its documentation first.

    Changes nothing the second time, so it is safe on an order that was saved.
    """
    technologies = technologies_of(placed)
    # The first page of each, then the second of each: a cut never hits only one of them.
    rounds = zip_longest(*(item.pages for item in technologies))
    pages = (page for group in rounds for page in group if page is not None)
    names = tuple(item.name for item in technologies)
    return placed.model_copy(
        update={
            "order": placed.order.model_copy(update={"technologies": names}),
            "read_first": tuple(dict.fromkeys((*placed.read_first, *pages))),
        }
    )
