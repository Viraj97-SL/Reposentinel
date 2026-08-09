"""Unit tests for the FastAPI monitoring/approval surface — previously had
zero dedicated test coverage despite being the only way to inspect run data
(/runs, /metrics, /knowledge) and the entry point for the approval webhook
that actually triggers publishing.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock

import pytest

# api.py reads DATABASE_URL at *import* time (module-level `os.environ[...]`),
# so it must be set before the first import anywhere in the test session.
os.environ.setdefault("DATABASE_URL", "postgresql://fake/test")

from fastapi.testclient import TestClient  # noqa: E402

from reposentinel import api as api_module  # noqa: E402
from reposentinel.schemas.core import ApprovalStatus  # noqa: E402


@pytest.fixture()
def mock_store(monkeypatch):
    store = MagicMock()
    monkeypatch.setattr(api_module, "store", store)
    return store


@pytest.fixture()
def mock_memory(monkeypatch):
    memory = MagicMock()
    monkeypatch.setattr(api_module, "memory", memory)
    return memory


@pytest.fixture()
def client(monkeypatch):
    # _run_publish constructs a real Orchestrator and calls asyncio.run() —
    # never let the approval webhook actually do that in a test.
    monkeypatch.setattr(api_module, "_run_publish", MagicMock())
    return TestClient(api_module.app)


class TestApproveEndpoint:
    def test_invalid_action_returns_400(self, client, mock_store):
        resp = client.get("/approve", params={"token": "abc", "action": "maybe"})
        assert resp.status_code == 400

    def test_unknown_token_returns_404(self, client, mock_store):
        mock_store.get_run_id_from_token.return_value = None
        resp = client.get("/approve", params={"token": "abc", "action": "approve"})
        assert resp.status_code == 404

    def test_expired_token_returns_404(self, client, mock_store):
        mock_store.get_run_id_from_token.return_value = "run-1"
        mock_store.update_approval_token.return_value = False
        resp = client.get("/approve", params={"token": "abc", "action": "approve"})
        assert resp.status_code == 404

    def test_approve_updates_token_and_schedules_publish(self, client, mock_store):
        mock_store.get_run_id_from_token.return_value = "run-1"
        mock_store.update_approval_token.return_value = True
        resp = client.get("/approve", params={"token": "abc", "action": "approve"})
        assert resp.status_code == 200
        assert "Successfully Approved" in resp.text
        mock_store.update_approval_token.assert_called_once()
        assert mock_store.update_approval_token.call_args[0][1] == ApprovalStatus.APPROVED

    def test_reject_does_not_schedule_publish(self, client, mock_store):
        mock_store.get_run_id_from_token.return_value = "run-1"
        mock_store.update_approval_token.return_value = True
        resp = client.get("/approve", params={"token": "abc", "action": "reject"})
        assert resp.status_code == 200
        assert "Successfully Rejected" in resp.text
        assert mock_store.update_approval_token.call_args[0][1] == ApprovalStatus.REJECTED

    def test_unexpected_error_returns_500(self, client, mock_store):
        mock_store.get_run_id_from_token.side_effect = RuntimeError("db down")
        resp = client.get("/approve", params={"token": "abc", "action": "approve"})
        assert resp.status_code == 500


class TestHealthEndpoint:
    def test_health_ok_with_runs(self, client, mock_store):
        mock_store.list_recent_runs.return_value = [{"status": "COMPLETED"}]
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok", "last_run_status": "COMPLETED"}
        mock_store.close.assert_called_once()

    def test_health_reports_no_runs(self, client, mock_store):
        mock_store.list_recent_runs.return_value = []
        resp = client.get("/health")
        assert resp.json()["last_run_status"] == "no_runs"

    def test_health_db_unreachable_returns_503(self, client, mock_store):
        mock_store.connect.side_effect = RuntimeError("connection refused")
        resp = client.get("/health")
        assert resp.status_code == 503
        # close() must still run even though connect() failed before it.
        mock_store.close.assert_called_once()


class TestMetricsEndpoint:
    def test_metrics_returns_historical_quality(self, client, mock_memory):
        mock_memory.get_historical_quality.return_value = [{"run_id": "run-1", "quality_score": 90.0}]
        resp = client.get("/metrics")
        assert resp.status_code == 200
        assert resp.json() == [{"run_id": "run-1", "quality_score": 90.0}]
        mock_memory.close.assert_called_once()

    def test_metrics_respects_limit_param(self, client, mock_memory):
        mock_memory.get_historical_quality.return_value = []
        client.get("/metrics", params={"limit": 5})
        mock_memory.get_historical_quality.assert_called_once_with(limit=5)

    def test_metrics_error_returns_500(self, client, mock_memory):
        mock_memory.get_historical_quality.side_effect = RuntimeError("boom")
        resp = client.get("/metrics")
        assert resp.status_code == 500


class TestRunsEndpoint:
    def test_list_runs_paginated_shape(self, client, mock_store):
        mock_store.list_recent_runs.return_value = [{"run_id": "run-1", "status": "COMPLETED"}]
        mock_store.get_verdicts_for_runs.return_value = {}
        resp = client.get("/runs", params={"limit": 10, "offset": 0})
        assert resp.status_code == 200
        body = resp.json()
        assert body["limit"] == 10
        assert body["offset"] == 0
        assert body["runs"] == [{"run_id": "run-1", "status": "COMPLETED", "health_verdict": None}]

    def test_list_runs_includes_health_verdict_per_row(self, client, mock_store):
        """The batched verdict lookup, not per-row queries -- was the whole
        point of get_verdicts_for_runs existing instead of N calls to
        get_run_health inside the loop.
        """
        mock_store.list_recent_runs.return_value = [
            {"run_id": "run-1", "status": "COMPLETED"},
            {"run_id": "run-2", "status": "COMPLETED"},
        ]
        mock_store.get_verdicts_for_runs.return_value = {"run-1": "healthy", "run-2": "degraded"}
        resp = client.get("/runs")
        rows = resp.json()["runs"]
        assert rows[0]["health_verdict"] == "healthy"
        assert rows[1]["health_verdict"] == "degraded"
        mock_store.get_verdicts_for_runs.assert_called_once_with(["run-1", "run-2"])

    def test_get_run_not_found_returns_404(self, client, mock_store):
        mock_store.get_run.return_value = None
        resp = client.get("/runs/missing-run")
        assert resp.status_code == 404

    def test_get_run_includes_agent_outputs(self, client, mock_store):
        mock_store.get_run.return_value = {"run_id": "run-1", "status": "COMPLETED"}
        mock_store.get_agent_output.side_effect = lambda run_id, agent: (
            {"quality_score": 90.0} if agent == "qa_validator" else None
        )
        resp = client.get("/runs/run-1")
        assert resp.status_code == 200
        body = resp.json()
        assert body["run"]["run_id"] == "run-1"
        assert body["agent_outputs"] == {"qa_validator": {"quality_score": 90.0}}


class TestRunHealthEndpoint:
    def test_returns_health_record(self, client, mock_store):
        mock_store.get_run_health.return_value = {
            "run_id": "run-1", "verdict": "degraded",
            "signals_json": [{"name": "source_zero_results", "detail": "youtube"}],
        }
        resp = client.get("/runs/run-1/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["verdict"] == "degraded"
        assert body["signals_json"][0]["name"] == "source_zero_results"

    def test_missing_health_record_returns_404(self, client, mock_store):
        mock_store.get_run_health.return_value = None
        resp = client.get("/runs/no-such-run/health")
        assert resp.status_code == 404

    def test_error_returns_500(self, client, mock_store):
        mock_store.get_run_health.side_effect = RuntimeError("db down")
        resp = client.get("/runs/run-1/health")
        assert resp.status_code == 500


class TestKnowledgeEndpoint:
    def test_knowledge_returns_topics_and_source_quality(self, client, mock_memory):
        mock_memory.get_all_knowledge.return_value = [{"topic": "Deep Learning", "best_quality_score": 90.0}]
        mock_memory.get_source_quality.return_value = {"tavily": 0.8}
        resp = client.get("/knowledge")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total_topics"] == 1
        assert body["source_quality"] == {"tavily": 0.8}

    def test_knowledge_error_returns_500(self, client, mock_memory):
        mock_memory.get_all_knowledge.side_effect = RuntimeError("boom")
        resp = client.get("/knowledge")
        assert resp.status_code == 500
