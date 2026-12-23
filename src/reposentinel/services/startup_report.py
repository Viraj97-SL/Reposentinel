"""Make a run that dies during startup visible.

An expired credential stops the pipeline in ``Orchestrator.__init__`` --
before the run row, the event trail and the failure email all exist. That is
how three consecutive weekly runs (2026-12-06, -13, -20) crashed on a dead
GITHUB_PAT with nothing in ``/runs`` and no email.
"""

from __future__ import annotations

import uuid

from reposentinel.config.settings import Settings
from reposentinel.schemas.core import PipelineStatus
from reposentinel.services.email_gateway import EmailGateway
from reposentinel.services.state_store import StateStore
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)


def report_publish_failure(settings: Settings, run_id: str, error: str) -> None:
    """Fail the approved run itself: the human was told a PR was on its way."""
    log.error("pipeline.publish_failed", run_id=run_id, error=error)
    store = StateStore(settings.database_url)
    try:
        store.connect()
        store.update_run_status(run_id, PipelineStatus.FAILED, "publisher", error)
    except Exception as exc:
        log.error("startup_report.db_write_failed", error=str(exc))
    finally:
        store.close()
    EmailGateway(settings, store).send_failure_notification(
        run_id, f"The approved update was NOT published: {error}"
    )


def report_startup_failure(settings: Settings, error: str) -> str:
    """Record and email a startup failure. Each channel is best-effort, so a
    dead database cannot suppress the email (or the reverse). Returns run_id."""
    run_id = str(uuid.uuid4())
    log.error("pipeline.startup_failed", run_id=run_id, error=error)
    store = StateStore(settings.database_url)
    try:
        store.connect()
        store.initialise_schema()
        store.create_run(run_id, config_snapshot={"model": settings.model_name})
        store.update_run_status(run_id, PipelineStatus.FAILED, "startup", error)
        store.save_run_health(
            run_id, verdict="failed", signals=[{"name": "startup_failure", "detail": error}]
        )
    except Exception as exc:
        log.error("startup_report.db_write_failed", error=str(exc))
    finally:
        store.close()
    EmailGateway(settings, store).send_failure_notification(run_id, error)
    return run_id
