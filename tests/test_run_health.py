"""Tests for services/run_health.py.

These exist because the actual production failures over the past months
(YouTube 403s, GitHub search's swallowed IndexError, a truncated
completeness check) all shared one property: the pipeline "succeeded" every
time. evaluate() is the fail-safe for that exact pattern -- these tests
pin each individual signal so a future regression that stops setting one
(e.g. someone "cleaning up" source_statistics) gets caught here first.
"""

from __future__ import annotations

from reposentinel.services.run_health import (
    MAX_LLM_PARSE_FAILURES,
    MIN_DISCOVERED_ITEMS,
    MIN_GENERATED_FILES,
    RunVerdict,
    evaluate,
)


def _healthy_state(**overrides) -> dict:
    base = {
        "error": None,
        "status": "COMPLETED",
        "content_scout_data": {
            "source_statistics": [
                {"source": "tavily", "total_found": 5, "after_filter": 3, "avg_relevance": 0.8},
                {"source": "arxiv", "total_found": 2, "after_filter": 2, "avg_relevance": 0.7},
            ],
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


class TestEvaluate:
    def test_fully_healthy_run_has_no_signals(self):
        health = evaluate(_healthy_state())
        assert health.verdict == RunVerdict.HEALTHY
        assert health.signals == []
        assert health.is_healthy is True

    def test_pipeline_error_is_failed_not_degraded(self):
        health = evaluate(_healthy_state(error="BadCredentialsException: 401"))
        assert health.verdict == RunVerdict.FAILED
        assert health.signals[0].name == "pipeline_error"

    def test_failed_status_without_error_message_is_still_failed(self):
        health = evaluate(_healthy_state(status="FAILED", error=None))
        assert health.verdict == RunVerdict.FAILED

    def test_source_returning_zero_results_is_degraded(self):
        state = _healthy_state()
        state["content_scout_data"]["source_statistics"].append(
            {"source": "youtube", "total_found": 0, "after_filter": 0, "avg_relevance": 0.0}
        )
        health = evaluate(state)
        assert health.verdict == RunVerdict.DEGRADED
        names = [s.name for s in health.signals]
        assert "source_zero_results" in names
        assert "youtube" in next(
            s.detail for s in health.signals if s.name == "source_zero_results"
        )

    def test_multiple_zero_result_sources_each_produce_their_own_signal(self):
        state = _healthy_state()
        state["content_scout_data"]["source_statistics"] = [
            {"source": "youtube", "total_found": 0, "after_filter": 0, "avg_relevance": 0.0},
            {"source": "tavily", "total_found": 0, "after_filter": 0, "avg_relevance": 0.0},
        ]
        health = evaluate(state)
        assert sum(1 for s in health.signals if s.name == "source_zero_results") == 2

    def test_low_discovered_items_is_degraded(self):
        state = _healthy_state()
        state["content_scout_data"]["discovered_content"] = []
        health = evaluate(state)
        assert health.verdict == RunVerdict.DEGRADED
        assert any(s.name == "low_discovered_items" for s in health.signals)

    def test_discovered_items_at_exactly_the_minimum_is_healthy(self):
        state = _healthy_state()
        state["content_scout_data"]["discovered_content"] = [{"title": "x"}] * MIN_DISCOVERED_ITEMS
        health = evaluate(state)
        assert not any(s.name == "low_discovered_items" for s in health.signals)

    def test_zero_generated_files_is_degraded(self):
        state = _healthy_state()
        state["synthesis_data"]["generated_files"] = {}
        health = evaluate(state)
        assert health.verdict == RunVerdict.DEGRADED
        assert any(s.name == "low_generated_files" for s in health.signals)

    def test_generated_files_at_exactly_the_minimum_is_healthy(self):
        state = _healthy_state()
        state["synthesis_data"]["generated_files"] = {
            f"docs/{i}.md": "x" for i in range(MIN_GENERATED_FILES)
        }
        health = evaluate(state)
        assert not any(s.name == "low_generated_files" for s in health.signals)

    def test_llm_parse_failures_summed_across_all_sources_is_degraded(self):
        state = _healthy_state()
        state["repo_analyst_data"]["llm_parse_failures"] = 1
        state["content_scout_data"]["llm_parse_failures"] = 2
        health = evaluate(state)
        assert health.verdict == RunVerdict.DEGRADED
        signal = next(s for s in health.signals if s.name == "llm_parse_failures")
        assert "3" in signal.detail

    def test_parse_failures_at_or_below_max_is_healthy(self):
        state = _healthy_state()
        for key in ("run_plan", "repo_analyst_data", "content_scout_data", "post_run_analysis"):
            state[key]["llm_parse_failures"] = MAX_LLM_PARSE_FAILURES
        health = evaluate(state)
        assert not any(s.name == "llm_parse_failures" for s in health.signals)

    def test_missing_state_keys_do_not_raise(self):
        """A run that failed before reaching content_scout/synthesis has
        None or missing values for those keys -- evaluate() must not crash
        trying to read stats off a stage that never ran.
        """
        health = evaluate({"error": None, "status": "COMPLETED"})
        assert health.verdict == RunVerdict.DEGRADED  # zero items/files by omission
        assert health.signals  # some combination of low_* signals, not a crash

    def test_multiple_signal_types_all_accumulate_without_escalating_past_degraded(self):
        state = _healthy_state()
        state["content_scout_data"]["discovered_content"] = []
        state["synthesis_data"]["generated_files"] = {}
        state["repo_analyst_data"]["llm_parse_failures"] = 1
        health = evaluate(state)
        assert health.verdict == RunVerdict.DEGRADED  # not some worse tier
        assert len(health.signals) >= 3
