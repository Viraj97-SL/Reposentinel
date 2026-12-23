"""Logger shared by the orchestrator's modules.

Named after the orchestrator so splitting it did not change the ``logger`` field.
"""

from __future__ import annotations

from reposentinel.utils.logging import get_logger

log = get_logger("reposentinel.agents.orchestrator")
