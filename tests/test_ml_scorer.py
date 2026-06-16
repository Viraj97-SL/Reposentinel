"""Unit tests for MLScorer — previously had zero dedicated test coverage."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from reposentinel.services.ml_scorer import MLScorer


@pytest.fixture()
def mock_store():
    store = MagicMock()
    cursor = MagicMock()
    cursor.__enter__ = MagicMock(return_value=cursor)
    cursor.__exit__ = MagicMock(return_value=False)
    store._cursor.return_value = cursor
    return store, cursor


class TestLoadFromDb:
    def test_loads_source_and_topic_weights(self, mock_store):
        store, cursor = mock_store
        cursor.fetchall.side_effect = [
            [{"source": "tavily", "avg_relevance": 0.8}],
            [{"topic": "Deep Learning", "best_score": 90.0}],
        ]
        scorer = MLScorer(store)
        scorer.load_from_db()
        assert scorer.get_source_weights() == {"tavily": 0.8}
        assert scorer.get_topic_weight("Deep Learning") == 0.9

    def test_load_failure_is_swallowed(self, mock_store):
        store, cursor = mock_store
        cursor.execute.side_effect = RuntimeError("db down")
        scorer = MLScorer(store)
        scorer.load_from_db()  # must not raise
        assert scorer.get_source_weights() == {}


class TestAdjustScore:
    def test_unknown_source_and_topic_use_neutral_weight(self):
        scorer = MLScorer(MagicMock())
        adjusted = scorer.adjust_score(0.8, source="unknown", topic="unknown")
        # 0.8*0.6 + 0.5*0.3 + 0.5*0.1 = 0.48 + 0.15 + 0.05 = 0.68
        assert adjusted == pytest.approx(0.68)

    def test_known_source_boosts_score(self):
        scorer = MLScorer(MagicMock())
        scorer._source_weights["tavily"] = 1.0
        adjusted = scorer.adjust_score(0.5, source="tavily")
        assert adjusted > scorer.adjust_score(0.5, source="unknown")

    def test_result_clamped_to_unit_interval(self):
        scorer = MLScorer(MagicMock())
        scorer._source_weights["tavily"] = 1.0
        scorer._topic_weights["x"] = 1.0
        assert scorer.adjust_score(1.0, source="tavily", topic="x") <= 1.0
        assert scorer.adjust_score(0.0, source="missing") >= 0.0

    def test_get_topic_weight_unknown_returns_none(self):
        scorer = MLScorer(MagicMock())
        assert scorer.get_topic_weight("Unknown Topic") is None
