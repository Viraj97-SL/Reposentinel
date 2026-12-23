"""Tests for redaction, content sanitising, path safety and the SSRF guard."""

from __future__ import annotations

import logging
import socket
import sys
from unittest.mock import patch

import pytest
from markdown_it import MarkdownIt

from reposentinel.utils.content_safety import is_safe_target_path, sanitise_markdown, slugify
from reposentinel.utils.llm_output import (
    is_truncated,
    parse_json_object,
    response_text,
    strip_outer_fence,
)
from reposentinel.utils.logging import _RedactingFormatter
from reposentinel.utils.markdown_guard import rendered_urls
from reposentinel.utils.redact import redact, redact_value, register_secrets
from reposentinel.utils.url_guard import is_public_url

OK = "https://ok.example/page"


class TestRedact:
    @pytest.mark.parametrize(
        "secret",
        [
            "github_pat_" + "a1B2" * 10,
            "ghp_" + "a" * 36,
            "AIza" + "x" * 35,
            "AQ." + "x" * 40,
            "tvly-dev-" + "x" * 20,
        ],
    )
    def test_masks_known_key_shapes(self, secret):
        assert secret not in redact(f"failed with {secret} oops")

    def test_masks_url_credentials_and_params(self):
        text = redact("postgresql://u:hunter2@db/x and https://h/p?q=1&key=abc123&z=2")
        assert "hunter2" not in text and "abc123" not in text
        assert "q=1" in text and "z=2" in text

    def test_nested_values(self):
        assert "hunter2" not in str(redact_value({"a": ["x://u:hunter2@h", {"b": ("ok", 1)}]}))

    @pytest.mark.parametrize(
        "text",
        [
            "redis://:hunter2@h/0",
            "postgresql://u:hun@ter2@h/x",
            "password=hunter2",
        ],
    )
    def test_masks_passwords(self, text):
        assert "ter2" not in redact(text)

    def test_registered_secrets_are_masked_exactly(self):
        try:
            register_secrets(["abcd efgh ijkl", "short"])
            assert redact("login abcd efgh ijkl short") == "login [REDACTED] short"
        finally:
            register_secrets([])

    @staticmethod
    def _format(msg, args, exc_info=None):
        record = logging.LogRecord("x", 20, "", 0, msg, args, exc_info)
        return _RedactingFormatter(logging.Formatter("%(message)s")).format(record)

    def test_formatter_covers_args_dicts_and_tracebacks(self):
        args = ("GET", "/approve?token=deadbeef&action=approve", 200)
        assert "deadbeef" not in self._format('"%s %s" %d', args)
        assert "deadbeef" not in self._format("url ?token=%s done", ("deadbeef",))
        assert "ghp_" not in self._format("v %(a)s", ({"a": "ghp_" + "a" * 36},))
        try:
            raise ValueError("https://h/p?key=deadbeef")
        except ValueError:
            assert "deadbeef" not in self._format("boom", None, sys.exc_info())


class TestSanitiseMarkdown:
    @pytest.mark.parametrize(
        "payload",
        [
            "[click](https://evil.example/x)",
            "![img](https://evil.example/track.png)",
            "[![badge](https://ok.example/page)](https://evil.example/x)",
            "see https://evil.example/x now",
            "(https://evil.example/x)",
            "visit www.evil.example today",
            "<https://evil.example/x>",
            "[ref]: https://evil.example/x",
            '<a href="https://evil.example/x">hi</a>',
            "<!-- hidden evil.example instructions -->",
            "<script>fetch('https://evil.example')</script>",
            "[x](javascript:alert('evil.example'))",
            "\\`[x](https://evil.example/x)\\`",
            "[x](//evil.example/x)",
            # Payloads found by the security review that defeated regexes alone
            "[x](https&#58;//evil.example/x)",
            "![t](https&colon;//evil.example/p.png)",
            "[x](https\\://evil.example/x)",
            "[x](/\\evil.example/x)",
            '<a title="<" href="https://evil.example/x">docs</a>',
            '<img alt="<" src="https://evil.example/p.png">',
            "~~~\n```\n~~~\n\n<a href='https://evil.example/x'>docs</a> [y](https://evil.example/y)\n\n```\nq\n```",
            "Use ```\n\n[y](https://evil.example/y) <script>alert(1)</script>\n\nand ``` here",
            "``` a`b\n\n[y](https://evil.example/y)\n\n```\nq\n```",
            '<a x="`" href="https://evil.example/x">d</a>`',
            "> [a]: //evil.example/x\n\n[click][a]",
            "See HTTPS://evil.example/x now",
            "_https://evil.example/x_",
            "| a |\n|---|\n| [x](https&#58;//evil.example/x) |",
            "- item\n  - [x](https&#58;//evil.example/x)",
            "```mermaid\nclick A 'https://evil.example/x'\n```",
        ],
    )
    def test_removes_unknown_links_and_active_content(self, payload):
        cleaned, _ = sanitise_markdown(f"# T\n\n{payload}\n\nbody", {OK})
        # Leftovers may survive only as inert code or unused definitions.
        assert not [u for u in rendered_urls(cleaned) if "evil" in u]
        assert "<script" not in MarkdownIt("commonmark").render(cleaned)
        assert "body" in cleaned

    def test_keeps_allowed_relative_and_code(self):
        content = f"# T\n\n[a]({OK}) [b](../x.md) [c](#top)\n\n```python\nget('https://api.example/v1')\n```\n"
        cleaned, removed = sanitise_markdown(content, {OK})
        assert cleaned == content
        assert removed == []

    def test_keeps_owner_html_but_not_new_html(self):
        existing = "<details>\n<!-- toc -->\n"
        cleaned, _ = sanitise_markdown(existing + "<iframe src=x></iframe>", set(), existing)
        assert cleaned == existing

    def test_keeps_every_link_the_owner_already_had(self):
        existing = (
            "# T\n\n[mail](mailto:a@b.example) see www.owner.example or <https://auto.example/x>\n\n"
            "[B](https://en.wikipedia.org/wiki/Bias_(statistics)) "
            "[F](https://en.wikipedia.org/wiki/Foo_(x)_bar) [r][1]\n\n[1]: https://ref.example/x\n"
        )
        assert sanitise_markdown(existing, set(), existing) == (existing, [])

    def test_allowed_url_with_parentheses(self):
        url = "https://en.wikipedia.org/wiki/Foo_(x)_bar"
        assert sanitise_markdown(f"[F]({url})", {url}) == (f"[F]({url})", [])

    def test_strips_invisible_characters(self):
        assert sanitise_markdown("a\u200bb\u202ec", set())[0] == "abc"


class TestPaths:
    @pytest.mark.parametrize(
        "path",
        [
            ".github/workflows/x.md",
            "../x.md",
            "/etc/x.md",
            "docs/../../x.md",
            "docs/x.yml",
            "a\\b.md",
            "docs//x.md",
            "",
            "docs/x.py",
            "docs/.hidden.md",
            "docs/x\n.md",
        ],
    )
    def test_unsafe(self, path):
        assert not is_safe_target_path(path)

    @pytest.mark.parametrize("path", ["README.md", "docs/rag/README.md", "03_AI/x_(shap,_lime).md"])
    def test_safe(self, path):
        assert is_safe_target_path(path)

    def test_slugify(self):
        assert slugify("Model Monitoring & Drift (v2)") == "model_monitoring_and_drift_v2"


class TestUrlGuard:
    @staticmethod
    def _resolve(ip):
        async def fake(*_a, **_k):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]

        return fake

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "url",
        [
            "http://postgres.railway.internal/",
            "http://localhost/",
            "http://127.0.0.1/",
            "http://169.254.169.254/latest/meta-data",
            "http://10.0.0.5/",
            "http://[::1]/",
            "http://224.0.0.1/",
            "http://[64:ff9b::a9fe:a9fe]/",
            "http://[oops",
            f"http://{'a' * 70}.example/",
            "https://example.com:5432/",
            "ftp://example.com/",
            "http://user:pw@example.com/",
            "nonsense",
        ],
    )
    async def test_blocks(self, url):
        assert not await is_public_url(url)

    @pytest.mark.asyncio
    async def test_resolution_decides(self):
        import asyncio

        loop = asyncio.get_running_loop()
        with patch.object(loop, "getaddrinfo", self._resolve("93.184.216.34")):
            assert await is_public_url("https://example.com/")
        with patch.object(loop, "getaddrinfo", self._resolve("192.168.1.1")):
            assert not await is_public_url("https://rebind.example/")


class TestLlmOutput:
    def test_response_text_skips_thinking_parts(self):
        class R:
            content = [{"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "42"}]

        assert response_text(R()) == "42"

    @pytest.mark.parametrize(
        "raw", ['{"a": 1}', '```json\n{"a": 1}\n```', 'Sure!\n{"a": 1}\nDone.']
    )
    def test_parse_json_object(self, raw):
        assert parse_json_object(raw) == {"a": 1}

    def test_parse_json_object_rejects_garbage(self):
        with pytest.raises(ValueError):
            parse_json_object("[1, 2]")

    def test_truncation(self):
        class R:
            response_metadata = {"finish_reason": "MAX_TOKENS"}

        assert is_truncated(R())
        assert not is_truncated(object())

    def test_strip_outer_fence_leaves_inner_code_alone(self):
        assert strip_outer_fence("```markdown\n# T\n```") == "# T"
        inner = "# T\n```python\nx\n```"
        assert strip_outer_fence(inner) == inner
