"""Regression test for the httpx request-URL secret leak.

`configure_logging()` sets the root logger to INFO via `logging.basicConfig`.
httpx/httpcore log every outbound request — including the full URL — at
INFO level through their own stdlib loggers, which propagate straight to
root. Since the YouTube search URL embeds `youtube_api_key` as a query
param, every single request (and its plaintext key) was written to
production logs for months. `configure_logging` must pin httpx/httpcore to
WARNING regardless of the app's configured level so this can't recur.
"""

from __future__ import annotations

import logging

from reposentinel.utils.logging import configure_logging


class TestConfigureLoggingSuppressesHttpxUrlLeak:
    def test_httpx_logger_pinned_to_warning_even_at_debug_level(self):
        configure_logging(level="DEBUG")
        assert logging.getLogger("httpx").level == logging.WARNING

    def test_httpcore_logger_pinned_to_warning_even_at_debug_level(self):
        configure_logging(level="DEBUG")
        assert logging.getLogger("httpcore").level == logging.WARNING

    def test_httpx_request_line_is_not_emitted_at_info(self, capsys):
        configure_logging(level="INFO")
        logging.getLogger("httpx").info(
            "HTTP Request: GET https://www.googleapis.com/youtube/v3/search?key=SECRET_KEY \"HTTP/1.1 403 Forbidden\""
        )
        captured = capsys.readouterr()
        assert "SECRET_KEY" not in captured.out
        assert "SECRET_KEY" not in captured.err
