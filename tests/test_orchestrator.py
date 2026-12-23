"""Regression + smoke tests for the Orchestrator.

Covers the orchestration-layer bugs found and fixed in this pass:

* ``state.get("error", "Unknown error")`` never falling back because the key
  exists with value ``None`` -> failure logs/emails showing "error: null".
* ``cache_inventory(run_id, run_id, ...)`` passing the run UUID where a git
  SHA was expected.
* ``cleanup_old_records`` (or anything else in ``_prepare_connections``)
  being able to take the whole run down before ``create_run`` ever lands a
  row, leaving nothing in the database to debug from.
* ``change_manifest`` being silently dropped between synthesis_engine and
  every downstream consumer (await_approval/publish/update_memory), because
  QAValidatorOutput has no such field and validation_data was used as the
  sole source of truth — this is *why* topic_history/run_metrics stayed
  empty even on fully successful runs.

Plus one end-to-end smoke test that drives a full ``run()`` with every
external dependency mocked, asserting the DB actually gets written to at
every stage.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from reposentinel.schemas.core import AgentOutput, AgentStatus, PipelineStatus

# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_conn():
    conn = MagicMock()
    conn.closed = False
    cursor = MagicMock()
    cursor.__enter__ = MagicMock(return_value=cursor)
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = None
    cursor.fetchall.return_value = []
    conn.cursor.return_value = cursor
    return conn


@pytest.fixture()
def orchestrator(settings, mock_conn):
    """A real Orchestrator (real agents, real services) wired to a mocked
    DB connection and a mocked GitHub client. Cheap to construct — none of
    the LLM client constructors make network calls.

    ``StateStore.connect``/``MemoryStore.connect`` are replaced outright
    (rather than patching ``psycopg2.connect`` only for the duration of this
    fixture) so the mocked connection stays wired in no matter when
    ``run()``/``_prepare_connections()`` is actually invoked by the test.
    """
    with (
        patch("reposentinel.agents.orchestrator.get_settings", return_value=settings),
        patch("reposentinel.services.github_client.Github"),
    ):
        from reposentinel.agents.orchestrator import Orchestrator

        orch = Orchestrator()

    def _attach(store):
        store._conn = mock_conn

    orch._store.connect = lambda: _attach(orch._store)
    orch._memory.connect = lambda: _attach(orch._memory)
    return orch


def _executed_sql(mock_conn) -> list[str]:
    return [c.args[0] for c in mock_conn.cursor.return_value.execute.call_args_list]


# ---------------------------------------------------------------------------
# error:null regression
# ---------------------------------------------------------------------------


class TestHandleFailureErrorMessage:
    @pytest.mark.asyncio
    async def test_builds_real_message_when_error_key_is_none(self, orchestrator):
        """The common case: QA exhausts retries and routes to "fail" without
        ever raising an exception, so state["error"] stays at its initial
        value of None. The old `state.get("error", "Unknown error")` never
        fell back because the key *exists* — this must produce a real
        message, not "None"."""
        state = {
            "run_id": "run-1",
            "error": None,
            "retry_count": 2,
            "validation_data": {"quality_score": 42.0, "decision": "FAIL"},
        }
        with (
            patch.object(orchestrator, "_update_status"),
            patch.object(orchestrator._email, "send_failure_notification") as mock_notify,
        ):
            result = await orchestrator._node_handle_failure(state)

        assert result["status"] == PipelineStatus.FAILED.value
        sent_error = mock_notify.call_args[0][1]
        assert sent_error is not None
        assert sent_error != "None"
        assert "42.0" in sent_error or "42" in sent_error


# ---------------------------------------------------------------------------
# Fail-fast preflight validation
# ---------------------------------------------------------------------------


class TestOrchestratorPreflight:
    """The pipeline's historical failure mode was silent degradation: a
    missing/invalid required secret never crashed anything, it just made
    individual agent calls fail and get logged as warnings deep in the run.
    Orchestrator() must now refuse to construct at all when required
    configuration is missing, so misconfiguration is a loud startup error
    instead of a mystery a few weeks later.
    """

    def test_construction_raises_on_missing_critical_config(self, settings):
        settings.gemini_api_key = ""
        with (
            patch("reposentinel.agents.orchestrator.get_settings", return_value=settings),
            patch("reposentinel.services.github_client.Github"),
        ):
            from reposentinel.agents.orchestrator import Orchestrator

            with pytest.raises(RuntimeError, match="gemini_api_key"):
                Orchestrator()

    def test_construction_succeeds_with_valid_config(self, settings):
        with (
            patch("reposentinel.agents.orchestrator.get_settings", return_value=settings),
            patch("reposentinel.services.github_client.Github"),
        ):
            from reposentinel.agents.orchestrator import Orchestrator

            Orchestrator()  # must not raise

    @pytest.mark.asyncio
    async def test_preserves_explicit_exception_error(self, orchestrator):
        state = {"run_id": "run-1", "error": "ValueError: something broke", "retry_count": 0}
        with (
            patch.object(orchestrator, "_update_status"),
            patch.object(orchestrator._email, "send_failure_notification") as mock_notify,
        ):
            await orchestrator._node_handle_failure(state)
        assert mock_notify.call_args[0][1] == "ValueError: something broke"


class TestErrorStateLogsEvent:
    @pytest.mark.asyncio
    async def test_error_state_records_pipeline_event(self, orchestrator):
        state = {"run_id": "run-1"}
        with patch.object(orchestrator._store, "log_event") as mock_log_event:
            orchestrator._error_state(state, ValueError("boom"))
        mock_log_event.assert_called_once()
        args, _ = mock_log_event.call_args
        assert args[0] == "run-1"
        assert args[1] == "node_error"


# ---------------------------------------------------------------------------
# cache_inventory argument-order regression
# ---------------------------------------------------------------------------


class TestCacheInventoryUsesRealSha:
    @pytest.mark.asyncio
    async def test_uses_head_sha_not_run_id(self, orchestrator):
        state = {
            "run_id": "run-1",
            "repo_url": "https://github.com/x/y",
            "target_branch": "main",
            "agent_timings_ms": {},
            "total_tokens": 0,
        }
        fake_output = AgentOutput(
            run_id="run-1",
            agent_name="repo_analyst",
            status=AgentStatus.SUCCESS,
            data={"head_sha": "deadbeef123", "content_inventory": [], "improvement_plan": []},
        )
        with (
            patch.object(
                orchestrator._repo_analyst, "execute", AsyncMock(return_value=fake_output)
            ),
            patch.object(orchestrator, "_save_output"),
            patch.object(orchestrator, "_update_status"),
            patch.object(orchestrator._store, "cache_inventory") as mock_cache,
        ):
            await orchestrator._node_analyze_repo(state)

        mock_cache.assert_called_once_with("run-1", "deadbeef123", fake_output.data)

    @pytest.mark.asyncio
    async def test_skips_cache_when_head_sha_missing(self, orchestrator):
        state = {
            "run_id": "run-1",
            "repo_url": "https://github.com/x/y",
            "target_branch": "main",
            "agent_timings_ms": {},
            "total_tokens": 0,
        }
        fake_output = AgentOutput(
            run_id="run-1",
            agent_name="repo_analyst",
            status=AgentStatus.SUCCESS,
            data={"content_inventory": [], "improvement_plan": []},
        )
        with (
            patch.object(
                orchestrator._repo_analyst, "execute", AsyncMock(return_value=fake_output)
            ),
            patch.object(orchestrator, "_save_output"),
            patch.object(orchestrator, "_update_status"),
            patch.object(orchestrator._store, "cache_inventory") as mock_cache,
        ):
            await orchestrator._node_analyze_repo(state)

        mock_cache.assert_not_called()


# ---------------------------------------------------------------------------
# change_manifest propagation regression
# ---------------------------------------------------------------------------


class TestChangeManifestPropagation:
    @pytest.mark.asyncio
    async def test_validate_carries_change_manifest_into_validation_data(self, orchestrator):
        """QAValidatorOutput has no change_manifest field of its own — every
        downstream consumer (await_approval/publish/update_memory) reads it
        off validation_data, so without this fix topic_history and
        run_metrics never record anything, even on a fully successful run."""
        manifest = [{"path": "docs/dl/README.md", "action": "create", "summary": "Added DL"}]
        state = {
            "run_id": "run-1",
            "repo_url": "https://github.com/x/y",
            "target_branch": "main",
            "repo_analyst_data": {},
            "synthesis_data": {"change_manifest": manifest, "generated_files": {}},
            "agent_timings_ms": {},
            "total_tokens": 0,
        }
        fake_output = AgentOutput(
            run_id="run-1",
            agent_name="qa_validator",
            status=AgentStatus.SUCCESS,
            data={
                "quality_score": 90.0,
                "decision": "PASS",
                "generated_files": {"docs/dl/README.md": "# DL"},
            },
        )
        with (
            patch.object(
                orchestrator._qa_validator, "execute", AsyncMock(return_value=fake_output)
            ),
            patch.object(orchestrator, "_save_output"),
            patch.object(orchestrator, "_update_status"),
        ):
            result = await orchestrator._node_validate(state)

        assert result["validation_data"]["change_manifest"] == manifest
        # Original qa_validator fields must still be present.
        assert result["validation_data"]["quality_score"] == 90.0


# ---------------------------------------------------------------------------
# _prepare_connections resilience
# ---------------------------------------------------------------------------


class TestPrepareConnectionsResilience:
    def test_create_run_happens_before_cleanup(self, orchestrator):
        """create_run must land a row before anything that can fail (cleanup,
        ML scorer load) runs, so log_event/etc. have a parent row to FK to
        even if something later in setup blows up."""
        call_order = []
        orchestrator._store.create_run = MagicMock(
            side_effect=lambda *a, **k: call_order.append("create_run")
        )
        orchestrator._store.cleanup_old_records = MagicMock(
            side_effect=lambda *a, **k: call_order.append("cleanup")
        )
        orchestrator._store.connect = MagicMock()
        orchestrator._store.initialise_schema = MagicMock()
        orchestrator._memory.connect = MagicMock()
        orchestrator._memory.initialise_schema = MagicMock()
        orchestrator._ml_scorer.load_from_db = MagicMock()

        orchestrator._prepare_connections("run-1", {"repo_url": "x"})

        assert call_order == ["create_run", "cleanup"]

    def test_cleanup_failure_does_not_propagate(self, orchestrator):
        """The bug that caused weeks of empty tables: a cleanup failure used
        to kill the entire run before create_run() even ran. Even with the
        cascade fix in place, this stays defensive."""
        orchestrator._store.connect = MagicMock()
        orchestrator._store.initialise_schema = MagicMock()
        orchestrator._store.create_run = MagicMock()
        orchestrator._store.cleanup_old_records = MagicMock(
            side_effect=RuntimeError("FK violation")
        )
        orchestrator._memory.connect = MagicMock()
        orchestrator._memory.initialise_schema = MagicMock()
        orchestrator._ml_scorer.load_from_db = MagicMock()

        orchestrator._prepare_connections("run-1", {"repo_url": "x"})  # must not raise

        orchestrator._store.create_run.assert_called_once()


# ---------------------------------------------------------------------------
# Token budget check — settings.token_budget_per_run had been configured
# and silently unenforced since it was added, because total_tokens was
# always 0 (the field didn't exist on AgentOutput). Warn-only by design: a
# budget estimate is not a reason to kill a real run.
# ---------------------------------------------------------------------------


class TestBudgetCheck:
    def test_logs_warning_when_over_budget(self, orchestrator):
        orchestrator._s.token_budget_per_run = 1000
        orchestrator._store.sum_tokens_for_run = MagicMock(return_value=1500)
        with patch("reposentinel.agents.orchestrator.log") as mock_log:
            orchestrator._check_budget("run-1")
        mock_log.warning.assert_called_once()
        assert mock_log.warning.call_args[0][0] == "orchestrator.budget_exceeded"

    def test_no_warning_when_under_budget(self, orchestrator):
        orchestrator._s.token_budget_per_run = 100_000
        orchestrator._store.sum_tokens_for_run = MagicMock(return_value=500)
        with patch("reposentinel.agents.orchestrator.log") as mock_log:
            orchestrator._check_budget("run-1")
        mock_log.warning.assert_not_called()

    def test_budget_check_failure_does_not_raise(self, orchestrator):
        orchestrator._store.sum_tokens_for_run = MagicMock(side_effect=RuntimeError("db down"))
        orchestrator._check_budget("run-1")  # must not raise

    def test_save_output_triggers_budget_check(self, orchestrator):
        """_save_output must call the budget check even when the save
        itself is what's being tested -- this is the actual wiring point,
        not just _check_budget in isolation.
        """
        orchestrator._store.save_agent_output = MagicMock()
        orchestrator._check_budget = MagicMock()
        output = AgentOutput(
            run_id="run-1",
            agent_name="planner",
            status=AgentStatus.SUCCESS,
            total_tokens=42,
            cost_usd=0.001,
        )
        orchestrator._save_output("run-1", output, {})
        orchestrator._check_budget.assert_called_once_with("run-1")
        orchestrator._store.save_agent_output.assert_called_once()
        assert orchestrator._store.save_agent_output.call_args.kwargs["cost_usd"] == 0.001


# ---------------------------------------------------------------------------
# Run health recording — the health verdict must be persisted (and, when
# degraded, emailed) even for runs where memory_enabled is False, since
# health is a diagnostic of this run, not a cross-run learning signal.
# ---------------------------------------------------------------------------


class TestRunHealthRecording:
    def _healthy_state(self, **overrides) -> dict:
        base = {
            "run_id": "run-1",
            "repo_url": "https://github.com/test-owner/test-repo",
            "target_branch": "main",
            "error": None,
            "status": "COMPLETED",
            "content_scout_data": {
                "source_statistics": [{"source": "tavily", "total_found": 5}],
                "discovered_content": [{"title": "x"}],
                "llm_parse_failures": 0,
            },
            "synthesis_data": {"generated_files": {"docs/x.md": "content"}},
            "repo_analyst_data": {"llm_parse_failures": 0},
            "run_plan": {"llm_parse_failures": 0},
            "post_run_analysis": {"llm_parse_failures": 0},
        }
        base.update(overrides)
        return base

    def test_record_run_health_persists_verdict(self, orchestrator):
        orchestrator._store.save_run_health = MagicMock()
        orchestrator._record_run_health(self._healthy_state())
        orchestrator._store.save_run_health.assert_called_once()
        assert orchestrator._store.save_run_health.call_args.kwargs["verdict"] == "healthy"

    def test_record_run_health_returns_verdict_object(self, orchestrator):
        from reposentinel.services.run_health import RunVerdict

        orchestrator._store.save_run_health = MagicMock()
        health = orchestrator._record_run_health(self._healthy_state())
        assert health.verdict == RunVerdict.HEALTHY

    def test_record_run_health_save_failure_does_not_raise(self, orchestrator):
        orchestrator._store.save_run_health = MagicMock(side_effect=RuntimeError("db down"))
        orchestrator._record_run_health(self._healthy_state())  # must not raise

    @pytest.mark.asyncio
    async def test_post_run_analyst_sends_degraded_notification_when_unhealthy(self, orchestrator):
        state = self._healthy_state(
            content_scout_data={
                "source_statistics": [],
                "discovered_content": [],
                "llm_parse_failures": 0,
            }
        )
        orchestrator._store.save_run_health = MagicMock()
        orchestrator._store.save_agent_output = MagicMock()
        orchestrator._memory.get_source_quality = MagicMock(return_value={})
        with (
            patch.object(
                orchestrator._post_run_analyst,
                "execute",
                AsyncMock(
                    return_value=AgentOutput(
                        run_id="run-1",
                        agent_name="post_run_analyst",
                        status=AgentStatus.SUCCESS,
                        data={},
                    )
                ),
            ),
            patch.object(orchestrator._email, "send_degraded_notification") as mock_notify,
        ):
            await orchestrator._node_post_run_analyst(state)
        mock_notify.assert_called_once()
        assert mock_notify.call_args[0][0] == "run-1"

    @pytest.mark.asyncio
    async def test_post_run_analyst_does_not_notify_when_healthy(self, orchestrator):
        state = self._healthy_state()
        orchestrator._store.save_run_health = MagicMock()
        orchestrator._store.save_agent_output = MagicMock()
        orchestrator._memory.get_source_quality = MagicMock(return_value={})
        with (
            patch.object(
                orchestrator._post_run_analyst,
                "execute",
                AsyncMock(
                    return_value=AgentOutput(
                        run_id="run-1",
                        agent_name="post_run_analyst",
                        status=AgentStatus.SUCCESS,
                        data={},
                    )
                ),
            ),
            patch.object(orchestrator._email, "send_degraded_notification") as mock_notify,
        ):
            await orchestrator._node_post_run_analyst(state)
        mock_notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_health_recorded_even_when_memory_disabled(self, orchestrator):
        orchestrator._s.memory_enabled = False
        orchestrator._store.save_run_health = MagicMock()
        result = await orchestrator._node_post_run_analyst(self._healthy_state())
        orchestrator._store.save_run_health.assert_called_once()
        assert result == {}  # early-return path for memory_enabled=False is unaffected


# ---------------------------------------------------------------------------
# Full pipeline smoke test
# ---------------------------------------------------------------------------


class TestOrchestratorSmoke:
    """Drive a complete, successful run() with every agent mocked at the
    execute() boundary but every DB write path real (against a mocked
    psycopg2 connection). This is the test that would have caught the
    weeks-long production outage: it asserts data actually lands in every
    table a healthy run is supposed to touch."""

    def _agent_output(self, name: str, data: dict) -> AgentOutput:
        return AgentOutput(
            run_id="smoke-run", agent_name=name, status=AgentStatus.SUCCESS, data=data
        )

    @pytest.mark.asyncio
    async def test_full_run_persists_data_through_every_stage(self, orchestrator, mock_conn):
        planner_out = self._agent_output(
            "planner", {"strategies": ["balanced"], "focus_areas": [], "skip_topics": []}
        )
        analyst_out = self._agent_output(
            "repo_analyst",
            {
                "content_inventory": [],
                "gap_analysis": [],
                "improvement_plan": [],
                "head_sha": "sha-abc123",
            },
        )
        scout_out = self._agent_output(
            "content_scout", {"discovered_content": [], "source_statistics": []}
        )
        synthesis_out = self._agent_output(
            "synthesis_engine",
            {
                "generated_files": {"docs/deep_learning/README.md": "# Deep Learning"},
                "change_manifest": [
                    {
                        "path": "docs/deep_learning/README.md",
                        "action": "create",
                        "summary": "Added DL",
                    }
                ],
            },
        )
        qa_out = self._agent_output(
            "qa_validator",
            {
                "quality_score": 91.0,
                "decision": "PASS",
                "generated_files": {"docs/deep_learning/README.md": "# Deep Learning"},
            },
        )

        with (
            patch.object(orchestrator._planner, "execute", AsyncMock(return_value=planner_out)),
            patch.object(
                orchestrator._repo_analyst, "execute", AsyncMock(return_value=analyst_out)
            ),
            patch.object(orchestrator._content_scout, "execute", AsyncMock(return_value=scout_out)),
            patch.object(orchestrator._synthesis, "execute", AsyncMock(return_value=synthesis_out)),
            patch.object(orchestrator._qa_validator, "execute", AsyncMock(return_value=qa_out)),
            patch("smtplib.SMTP") as mock_smtp,
        ):
            mock_smtp.return_value.__enter__ = MagicMock(return_value=mock_smtp.return_value)
            mock_smtp.return_value.__exit__ = MagicMock(return_value=False)
            await orchestrator.run()

        executed = _executed_sql(mock_conn)
        joined = "\n".join(executed)

        # The run row must exist before anything else.
        assert "INSERT INTO pipeline_runs" in joined
        # Every agent's output got persisted (planner, repo_analyst,
        # content_scout, synthesis_engine, qa_validator = 5 calls).
        assert sum("INSERT INTO agent_outputs" in sql for sql in executed) == 5
        # The forensic event trail recorded the run's status transitions.
        assert "INSERT INTO pipeline_events" in joined
        # change_manifest actually reached memory: topic_history + run_metrics written.
        assert "INSERT INTO topic_history" in joined
        assert "INSERT INTO run_metrics" in joined
        # Final state reached AWAITING_APPROVAL, not FAILED.
        update_calls = [
            c.args
            for c in mock_conn.cursor.return_value.execute.call_args_list
            if "UPDATE pipeline_runs" in c.args[0]
        ]
        assert any("AWAITING_APPROVAL" in str(call) for call in update_calls)
        assert not any("FAILED" in str(call) for call in update_calls)

    @pytest.mark.asyncio
    async def test_full_run_survives_a_poisoned_cleanup(self, orchestrator, mock_conn):
        """Regression for the exact production incident: cleanup_old_records
        raises a FK violation (simulating the pre-cascade-fix schema), and
        the run must still complete and persist its own data instead of
        dying silently with an aborted transaction."""
        import psycopg2

        cursor = mock_conn.cursor.return_value

        def flaky_execute(sql, *args, **kwargs):
            if "DELETE FROM pipeline_runs" in sql:
                raise psycopg2.errors.ForeignKeyViolation(
                    "still referenced from table agent_outputs"
                )
            return None  # mimic the default (no-op) Mock behaviour for every other statement

        cursor.execute.side_effect = flaky_execute

        planner_out = self._agent_output(
            "planner", {"strategies": [], "focus_areas": [], "skip_topics": []}
        )
        analyst_out = self._agent_output(
            "repo_analyst", {"content_inventory": [], "gap_analysis": [], "improvement_plan": []}
        )
        scout_out = self._agent_output(
            "content_scout", {"discovered_content": [], "source_statistics": []}
        )
        synthesis_out = self._agent_output(
            "synthesis_engine", {"generated_files": {"a.md": "x"}, "change_manifest": []}
        )
        qa_out = self._agent_output(
            "qa_validator",
            {"quality_score": 80.0, "decision": "PASS", "generated_files": {"a.md": "x"}},
        )

        with (
            patch.object(orchestrator._planner, "execute", AsyncMock(return_value=planner_out)),
            patch.object(
                orchestrator._repo_analyst, "execute", AsyncMock(return_value=analyst_out)
            ),
            patch.object(orchestrator._content_scout, "execute", AsyncMock(return_value=scout_out)),
            patch.object(orchestrator._synthesis, "execute", AsyncMock(return_value=synthesis_out)),
            patch.object(orchestrator._qa_validator, "execute", AsyncMock(return_value=qa_out)),
            patch("smtplib.SMTP") as mock_smtp,
        ):
            mock_smtp.return_value.__enter__ = MagicMock(return_value=mock_smtp.return_value)
            mock_smtp.return_value.__exit__ = MagicMock(return_value=False)
            await orchestrator.run()  # must not raise

        executed = _executed_sql(mock_conn)
        joined = "\n".join(executed)
        assert "INSERT INTO pipeline_runs" in joined
        update_calls = [
            c.args
            for c in mock_conn.cursor.return_value.execute.call_args_list
            if "UPDATE pipeline_runs" in c.args[0]
        ]
        assert any("AWAITING_APPROVAL" in str(call) for call in update_calls)
