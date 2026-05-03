"""MLScorer — lightweight relevance scorer trained on historical run data."""

from __future__ import annotations

from typing import Any, Dict, Optional

from reposentinel.utils.logging import get_logger

log = get_logger(__name__)


class MLScorer:
    """
    Scores content relevance using exponential moving averages from past runs.

    The scorer loads per-source quality history from the state store and applies
    a simple weighted adjustment on top of raw relevance scores. This avoids
    external ML dependencies while still making the pipeline adaptive.
    """

    def __init__(self, state_store: Any) -> None:
        self._store = state_store
        self._source_weights: Dict[str, float] = {}
        self._topic_weights: Dict[str, float] = {}

    def load_from_db(self) -> None:
        """Populate scorer weights from historical source quality and run metrics."""
        try:
            with self._store._cursor() as cur:
                cur.execute("SELECT source, avg_relevance FROM source_quality")
                for row in cur.fetchall():
                    self._source_weights[row["source"]] = float(row["avg_relevance"])

            with self._store._cursor() as cur:
                cur.execute(
                    """
                    SELECT topic, MAX(quality_score) AS best_score
                    FROM topic_history
                    GROUP BY topic
                    """
                )
                for row in cur.fetchall():
                    self._topic_weights[row["topic"]] = float(row["best_score"]) / 100.0

            log.info(
                "ml_scorer.loaded",
                sources=len(self._source_weights),
                topics=len(self._topic_weights),
            )
        except Exception as exc:
            log.warning("ml_scorer.load_failed", error=str(exc))

    def adjust_score(
        self,
        raw_score: float,
        source: str,
        topic: str = "",
    ) -> float:
        """Return an adjusted relevance score in [0, 1]."""
        source_weight = self._source_weights.get(source, 0.5)
        topic_weight = self._topic_weights.get(topic, 0.5) if topic else 0.5
        adjusted = raw_score * 0.6 + source_weight * 0.3 + topic_weight * 0.1
        return min(1.0, max(0.0, adjusted))

    def get_source_weights(self) -> Dict[str, float]:
        return dict(self._source_weights)

    def get_topic_weight(self, topic: str) -> Optional[float]:
        return self._topic_weights.get(topic)
