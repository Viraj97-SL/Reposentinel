"""Tests for the approval webhook and the authenticated monitoring API."""

from __future__ import annotations

import os
from html import unescape
from unittest.mock import MagicMock

import pytest

# api.py reads DATABASE_URL at *import* time (module-level `os.environ[...]`),
# so it must be set before the first import anywhere in the test session.
os.environ.setdefault("DATABASE_URL", "postgresql://fake/test")

from fastapi.testclient import TestClient  # noqa: E402

from reposentinel import api as api_module  # noqa: E402
from reposentinel.lessons.lesson_plan import MAX_NOTE_CHARS, OwnerNoteError  # noqa: E402
from reposentinel.lessons.rules import Rule  # noqa: E402
from reposentinel.schemas.core import ApprovalStatus  # noqa: E402
from reposentinel.services.lesson_memory import Decision  # noqa: E402
from reposentinel.services.lesson_plans import PLAN_KIND, PLAN_WORKFLOW  # noqa: E402
from tests.test_lesson_plan import a_plan  # noqa: E402

AUTH = {"Authorization": "Bearer test-token"}
PROTECTED = ["/runs", "/runs/run-1", "/runs/run-1/health", "/metrics", "/knowledge"]


@pytest.fixture()
def store():
    return MagicMock()


@pytest.fixture()
def memory():
    return MagicMock()


@pytest.fixture()
def publish(monkeypatch):
    mock = MagicMock()
    monkeypatch.setattr(api_module, "_run_publish", mock)
    return mock


@pytest.fixture()
def client(monkeypatch, settings, store, memory, publish):
    settings.api_auth_token = "test-token"
    monkeypatch.setattr(api_module, "get_settings", lambda: settings)
    monkeypatch.setattr(api_module, "rate_limiter", api_module.RateLimiter(1000, 60))
    monkeypatch.setitem(api_module.app.dependency_overrides, api_module.get_store, lambda: store)
    monkeypatch.setitem(api_module.app.dependency_overrides, api_module.get_memory, lambda: memory)
    return TestClient(api_module.app, raise_server_exceptions=False)


class TestApproval:
    def test_get_only_shows_confirmation(self, client, store, publish):
        """Mail scanners GET every link: a GET must never decide anything."""
        store.is_token_pending.return_value = True
        resp = client.get("/approve", params={"token": "abc", "action": "approve"})
        assert resp.status_code == 200
        assert 'method="post"' in resp.text
        store.consume_approval_token.assert_not_called()
        publish.assert_not_called()

    def test_get_escapes_token(self, client, store):
        store.is_token_pending.return_value = True
        resp = client.get("/approve", params={"token": '"><script>x</script>', "action": "approve"})
        assert "<script>" not in resp.text

    def test_get_dead_link_returns_404(self, client, store):
        store.is_token_pending.return_value = False
        assert client.get("/approve", params={"token": "a", "action": "approve"}).status_code == 404

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_invalid_action_returns_400(self, client, method):
        kwargs = {"params" if method == "get" else "data": {"token": "a", "action": "maybe"}}
        assert getattr(client, method)("/approve", **kwargs).status_code == 400

    def test_post_approve_publishes(self, client, store, publish):
        store.consume_approval_token.return_value = "run-1"
        resp = client.post("/approve", data={"token": "abc", "action": "approve"})
        assert resp.status_code == 200
        assert store.consume_approval_token.call_args[0][:2] == ("abc", ApprovalStatus.APPROVED)
        publish.assert_called_once_with("run-1")

    def test_post_reject_does_not_publish(self, client, store, publish):
        store.consume_approval_token.return_value = "run-1"
        resp = client.post("/approve", data={"token": "abc", "action": "reject"})
        assert "Successfully Rejected" in resp.text
        assert store.consume_approval_token.call_args[0][1] is ApprovalStatus.REJECTED
        publish.assert_not_called()

    def test_post_refused_token_returns_404(self, client, store, publish):
        store.consume_approval_token.return_value = None
        assert client.post("/approve", data={"token": "a", "action": "approve"}).status_code == 404
        publish.assert_not_called()

    def test_post_oversized_body_returns_413(self, client):
        assert (
            client.post("/approve", data={"token": "a" * 5000, "action": "approve"}).status_code
            == 413
        )


class TestSecurity:
    @pytest.mark.parametrize("path", PROTECTED)
    def test_requires_token(self, client, path):
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401

    @pytest.mark.parametrize("path", PROTECTED)
    def test_fails_closed_when_unconfigured(self, client, settings, path):
        settings.api_auth_token = ""
        assert client.get(path, headers=AUTH).status_code == 503

    @pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
    def test_schema_not_published(self, client, path):
        assert client.get(path).status_code == 404

    def test_errors_do_not_leak_internals(self, client, store):
        store.list_recent_runs.side_effect = RuntimeError("host=postgres.internal password=x")
        for path in ("/runs", "/health"):
            resp = client.get(path, headers=AUTH)
            assert resp.status_code in (500, 503)
            assert "postgres.internal" not in resp.text

    def test_security_headers_present(self, client, store):
        store.list_recent_runs.return_value = []
        headers = client.get("/health").headers
        assert headers["referrer-policy"] == "no-referrer"
        assert "default-src 'none'" in headers["content-security-policy"]

    def test_rate_limit_is_per_client(self, client, store, monkeypatch):
        store.list_recent_runs.return_value = []
        monkeypatch.setattr(api_module, "rate_limiter", api_module.RateLimiter(2, 60))
        codes = [
            client.get("/health", headers={"x-real-ip": "1.1.1.1"}).status_code for _ in range(3)
        ]
        assert codes == [200, 200, 429]
        assert client.get("/health", headers={"x-real-ip": "2.2.2.2"}).status_code == 200

    def test_rate_limit_groups_ipv6_customers_and_bad_headers(self):
        def key(value):
            request = MagicMock(headers={"x-real-ip": value})
            return api_module._client_key(request)

        assert key("2001:db8:1:2::1") == key("2001:db8:1:2:ffff::9")
        assert key("x" * 5000) == key("garbage")

    def test_rate_limit_window_resets(self):
        limiter = api_module.RateLimiter(1, 0.0)
        assert limiter.allow("a") and limiter.allow("a")

    def test_each_request_gets_its_own_connection(self):
        """A shared store let one request close another's connection."""
        first, second = api_module.get_store(), api_module.get_store()
        assert next(first) is not next(second)
        first.close()
        second.close()


class TestMonitoring:
    def test_health_with_runs(self, client, store):
        store.list_recent_runs.return_value = [{"status": "COMPLETED"}]
        assert client.get("/health").json() == {"status": "ok", "last_run_status": "COMPLETED"}

    def test_health_skips_key_checks(self, client, store):
        """SPEC-002: Wednesday's check must not hide Sunday's failure."""
        store.list_recent_runs.return_value = [
            {"status": "COMPLETED", "config_snapshot": {"workflow": "key-check"}},
            {"status": "FAILED", "config_snapshot": {"model": "x"}},
        ]
        assert client.get("/health").json()["last_run_status"] == "FAILED"

    def test_health_no_runs(self, client, store):
        store.list_recent_runs.return_value = []
        assert client.get("/health").json()["last_run_status"] == "no_runs"

    def test_metrics(self, client, memory):
        memory.get_historical_quality.return_value = [{"run_id": "r", "quality_score": 90.0}]
        resp = client.get("/metrics", params={"limit": 5}, headers=AUTH)
        assert resp.json() == [{"run_id": "r", "quality_score": 90.0}]
        memory.get_historical_quality.assert_called_once_with(limit=5)

    def test_limit_is_bounded(self, client):
        assert client.get("/runs", params={"limit": 10_000}, headers=AUTH).status_code == 422

    def test_runs_honour_offset_and_include_verdicts(self, client, store):
        store.list_recent_runs.return_value = [{"run_id": "run-1"}, {"run_id": "run-2"}]
        store.get_verdicts_for_runs.return_value = {"run-1": "healthy"}
        body = client.get("/runs", params={"limit": 2, "offset": 4}, headers=AUTH).json()
        store.list_recent_runs.assert_called_once_with(limit=2, offset=4)
        assert [r["health_verdict"] for r in body["runs"]] == ["healthy", None]

    def test_run_detail(self, client, store):
        store.get_run.return_value = {"run_id": "run-1"}
        store.get_agent_output.side_effect = lambda _r, a: {"q": 1} if a == "qa_validator" else None
        body = client.get("/runs/run-1", headers=AUTH).json()
        assert body == {"run": {"run_id": "run-1"}, "agent_outputs": {"qa_validator": {"q": 1}}}

    def test_missing_run_and_health_return_404(self, client, store):
        store.get_run.return_value = None
        store.get_run_health.return_value = None
        assert client.get("/runs/x", headers=AUTH).status_code == 404
        assert client.get("/runs/x/health", headers=AUTH).status_code == 404

    def test_run_health(self, client, store):
        store.get_run_health.return_value = {"run_id": "r", "verdict": "degraded"}
        assert client.get("/runs/r/health", headers=AUTH).json()["verdict"] == "degraded"

    def test_knowledge(self, client, memory):
        memory.get_all_knowledge.return_value = [{"topic": "DL"}]
        memory.get_source_quality.return_value = {"tavily": 0.8}
        body = client.get("/knowledge", headers=AUTH).json()
        assert body["total_topics"] == 1
        assert body["source_quality"] == {"tavily": 0.8}


def test_failed_publish_after_approval_is_reported(monkeypatch, settings):
    monkeypatch.setattr(api_module, "get_settings", lambda: settings)
    monkeypatch.setattr(
        "reposentinel.agents.orchestrator.Orchestrator",
        MagicMock(side_effect=RuntimeError("dead PAT")),
    )
    report = MagicMock()
    monkeypatch.setattr(api_module, "report_publish_failure", report)
    api_module._run_publish("run-1")
    assert report.call_args[0][1] == "run-1"  # the approved run, not a new one
    assert "dead PAT" in report.call_args[0][2]


# -- Decision links and rules (SPEC-006) --------------------------------------


@pytest.fixture()
def lessons(monkeypatch, client):
    mock = MagicMock()
    monkeypatch.setitem(
        api_module.app.dependency_overrides, api_module.get_lesson_memory, lambda: mock
    )
    mock.open_decision.return_value = Decision(kind="rule", subject="3", action="approve")
    mock.get_rule.return_value = a_rule()
    return mock


def a_rule(**changed):
    base = {
        "id": 3,
        "text": "Never write <b>always</b> & explain why.",
        "reason": "It was wrong.",
        "scope": "all",
        "error_type": "style",
        "status": "proposed",
        "pr_number": 7,
    }
    return Rule.model_validate(base | changed)


class TestDecide:
    def test_opening_a_link_changes_nothing(self, client, lessons):
        """SPEC-006 FR-4, AC-4: the page shows the exact rule and a button."""
        resp = client.get("/decide", params={"token": "abc"})
        assert resp.status_code == 200 and 'method="post"' in resp.text
        assert a_rule().text in unescape(resp.text) and "<b>" not in resp.text
        lessons.decide.assert_not_called()

    def test_get_escapes_the_token(self, client, lessons):
        """SPEC-006 FR-4."""
        resp = client.get("/decide", params={"token": '"><script>x</script>'})
        assert "<script>" not in resp.text

    def test_dead_links_return_404(self, client, lessons):
        """SPEC-006 FR-4: used, unknown kind, rule gone or already decided."""
        lessons.get_rule.return_value = a_rule(status="active")
        assert client.get("/decide", params={"token": "a"}).status_code == 404
        lessons.get_rule.return_value = None
        assert client.get("/decide", params={"token": "a"}).status_code == 404
        lessons.open_decision.return_value = Decision(kind="plan", subject="x", action="reject")
        assert client.get("/decide", params={"token": "a"}).status_code == 404
        lessons.open_decision.return_value = None
        assert client.get("/decide", params={"token": "a"}).status_code == 404

    def test_confirming_uses_only_the_token(self, client, lessons):
        """SPEC-006 FR-4, AC-4: the form cannot choose another action."""
        lessons.decide.return_value = Decision(kind="rule", subject="3", action="reject")
        resp = client.post("/decide", data={"token": "abc", "action": "approve"})
        assert resp.status_code == 200 and "reject" in resp.text
        lessons.decide.assert_called_once_with("abc")

    def test_refused_link_returns_404(self, client, lessons):
        """SPEC-006 FR-4."""
        lessons.decide.return_value = None
        assert client.post("/decide", data={"token": "a"}).status_code == 404

    def test_oversized_body_is_refused(self, client, lessons):
        """SPEC-006 NFR-1."""
        assert client.post("/decide", data={"token": "a" * 5000}).status_code == 413
        lessons.decide.assert_not_called()


class TestRules:
    def test_rules_need_the_bearer_token(self, client, lessons, settings):
        """SPEC-006 NFR-1: denied by default."""
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            assert client.get("/rules", headers=headers).status_code == 401
            assert client.post("/rules/3/retire", headers=headers).status_code == 401
        settings.api_auth_token = ""
        assert client.post("/rules/3/retire", headers=AUTH).status_code == 503
        lessons.retire_rule.assert_not_called()

    def test_rules_are_listed_with_their_repeats(self, client, lessons):
        """SPEC-006 FR-7."""
        lessons.list_rules.return_value = (a_rule(status="active", repeats=2),)
        body = client.get("/rules", params={"limit": 5}, headers=AUTH).json()
        assert body["rules"][0]["repeats"] == 2 and body["rules"][0]["status"] == "active"
        lessons.list_rules.assert_called_once_with(5, 0)

    def test_retire(self, client, lessons):
        """SPEC-006 FR-7."""
        lessons.retire_rule.return_value = True
        assert client.post("/rules/3/retire", headers=AUTH).json()["status"] == "retired"
        lessons.retire_rule.return_value = False
        assert client.post("/rules/3/retire", headers=AUTH).status_code == 404
        assert client.post("/rules/0/retire", headers=AUTH).status_code == 422

    def test_lesson_memory_uses_the_connection_of_the_request(self, store):
        """One connection for each request."""
        assert api_module.get_lesson_memory(store)._store is store


# -- Plans of the next lesson (SPEC-006, FR-12) -------------------------------


class TestDecidePlan:
    @pytest.fixture(autouse=True)
    def _a_plan_waits(self, lessons):
        lessons.get_plan.return_value = a_plan(rationale="<b>why</b>")
        self.link(lessons, "narrow")

    @staticmethod
    def link(lessons, action):
        decision = Decision(kind=PLAN_KIND, subject="4", action=action)
        lessons.open_decision.return_value = lessons.decide.return_value = decision

    def test_opening_a_link_shows_the_plan_and_changes_nothing(self, client, lessons):
        """SPEC-006 FR-12, NFR-1: only narrowing asks for a note."""
        page = client.get("/decide", params={"token": "abc"})
        assert page.status_code == 200 and "<textarea" in page.text
        assert f'maxlength="{MAX_NOTE_CHARS}"' in page.text
        assert "Retrieval from Scratch" in page.text and "<b>why" not in page.text
        assert "public" in page.text
        self.link(lessons, "reject")
        page = client.get("/decide", params={"token": "abc"})
        assert page.status_code == 200 and "<textarea" not in page.text
        lessons.decide.assert_not_called()

    def test_a_plan_that_no_longer_waits_has_a_dead_link(self, client, lessons):
        """SPEC-006 FR-12: used, replaced, too old or already answered."""
        for plan in (None, a_plan("narrowed", "x")):
            lessons.get_plan.return_value = plan
            assert client.get("/decide", params={"token": "a"}).status_code == 404

    def test_the_note_is_cleaned_before_it_is_stored(self, client, lessons):
        """SPEC-006 FR-12, NFR-1."""
        data = {"token": "abc", "note": " only\r\nBM25\u200b "}
        assert client.post("/decide", data=data).status_code == 200
        lessons.decide.assert_called_once_with("abc", "only BM25")

    def test_the_longest_note_fits_in_any_script(self, client, lessons):
        """SPEC-006 FR-12."""
        note = "\u4f60" * MAX_NOTE_CHARS
        data = {"token": "a" * 43, "note": note}
        assert client.post("/decide", data=data).status_code == 200
        lessons.decide.assert_called_once_with("a" * 43, note)

    def test_a_long_or_missing_note_is_explained(self, client, lessons):
        """SPEC-006 FR-12, NFR-1."""
        data = {"token": "abc", "note": "a" * (MAX_NOTE_CHARS + 1)}
        resp = client.post("/decide", data=data)
        assert resp.status_code == 400 and str(MAX_NOTE_CHARS) in resp.text
        lessons.decide.assert_not_called()
        lessons.decide.side_effect = OwnerNoteError("Write what to narrow.")
        resp = client.post("/decide", data={"token": "abc"})
        assert resp.status_code == 400 and "narrow" in resp.text


def test_a_plan_does_not_hide_a_failed_lesson_run(client, store):
    """SPEC-006 FR-13: /health shows the last lesson run."""
    store.list_recent_runs.return_value = [
        {"status": "COMPLETED", "config_snapshot": {"workflow": PLAN_WORKFLOW}},
        {"status": "FAILED", "config_snapshot": {"workflow": "v2"}},
    ]
    assert client.get("/health").json()["last_run_status"] == "FAILED"
