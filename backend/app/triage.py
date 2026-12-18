"""Read-only incident triage agent endpoints."""

import logging
import time
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_client import OpenRouterClient, OpenRouterError, get_openrouter_client
from app.ai_prompts import incident_triage_messages
from app.database import get_db
from app.log_redaction import redact_secrets
from app.models import Incident, IncidentIngestion, IncidentTriage, User
from app.schemas import IncidentTriageRead, TriageAnalysis
from app.security import get_current_user, require_roles

router = APIRouter(prefix="/incidents", tags=["incident triage"])
logger = logging.getLogger(__name__)
MAX_TRIAGE_LOG_CHARS = 90_000


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={"code": "incident_not_found", "message": "Incident not found"},
    )


async def _get_visible_incident(
    db: AsyncSession, incident_id: int, user: User
) -> Incident:
    query = select(Incident).where(
        Incident.id == incident_id,
        Incident.deleted_at.is_(None),
    )
    if user.role != "admin":
        query = query.where(Incident.owner_id == user.id)
    incident = await db.scalar(query)
    if incident is None:
        raise _not_found()
    return incident


def _analysis_without_secrets(analysis: TriageAnalysis) -> TriageAnalysis:
    sanitized = {
        key: redact_secrets(value) if isinstance(value, str) else value
        for key, value in analysis.model_dump(mode="python").items()
    }
    for field in ("affected_components", "recommended_next_steps", "uncertainty_notes"):
        sanitized[field] = [redact_secrets(value) for value in sanitized[field]]
    sanitized["evidence"] = [
        {"source": item["source"], "observation": redact_secrets(item["observation"])}
        for item in sanitized["evidence"]
    ]
    return TriageAnalysis.model_validate(sanitized)


@router.post(
    "/{incident_id}/triage",
    response_model=IncidentTriageRead,
    status_code=status.HTTP_201_CREATED,
)
async def initiate_incident_triage(
    incident_id: Annotated[int, Path(gt=0)],
    user: User = Depends(require_roles("admin", "developer")),
    db: AsyncSession = Depends(get_db),
    llm: OpenRouterClient = Depends(get_openrouter_client),
) -> IncidentTriage:
    incident = await _get_visible_incident(db, incident_id, user)
    ingestion = await db.scalar(
        select(IncidentIngestion)
        .where(IncidentIngestion.incident_id == incident.id)
        .order_by(IncidentIngestion.created_at.desc(), IncidentIngestion.id.desc())
    )

    raw_logs = (ingestion.redacted_log_text or "") if ingestion else ""
    logs = raw_logs[-MAX_TRIAGE_LOG_CHARS:]
    incident_data = {
        "title": incident.title,
        "description": incident.description,
        "current_severity": incident.severity,
        "current_status": incident.status,
        "created_at": incident.created_at.isoformat() if incident.created_at else None,
        "ingestion": None,
    }
    if ingestion:
        incident_data["ingestion"] = {
            "source_type": ingestion.source_type,
            "repository_full_name": ingestion.repository_full_name,
            "workflow_id": ingestion.workflow_id,
            "workflow_name": ingestion.workflow_name,
            "workflow_path": ingestion.workflow_path,
            "workflow_run_id": ingestion.workflow_run_id,
            "workflow_run_number": ingestion.workflow_run_number,
            "run_attempt": ingestion.run_attempt,
            "commit_sha": ingestion.commit_sha,
            "branch": ingestion.branch,
            "failure_metadata": ingestion.failure_metadata or {},
            "logs_truncated": len(raw_logs) > len(logs),
        }

    try:
        messages = incident_triage_messages(incident_data=incident_data, logs=logs)
    except ValueError:
        raise HTTPException(
            status_code=413,
            detail={"code": "triage_input_too_large", "message": "Incident evidence exceeds the triage limit"},
        ) from None

    started_clock = time.monotonic()
    execution = IncidentTriage(
        incident_id=incident.id,
        created_by_id=user.id,
        status="running",
        requested_model=llm.config.openrouter_model,
        input_characters=sum(len(message["content"]) for message in messages),
    )
    db.add(execution)
    await db.commit()
    await db.refresh(execution)
    execution_id = execution.id
    incident_id_value = incident.id

    try:
        result = await llm.complete_json(
            messages=messages,
            response_model=TriageAnalysis,
            agent_name="incident_triage",
            incident_id=incident.id,
        )
        analysis = _analysis_without_secrets(TriageAnalysis.model_validate(result.data))
        execution.status = "succeeded"
        execution.analysis = analysis.model_dump(mode="json")
        execution.model_used = result.model_used
        execution.generation_id = result.generation_id
        execution.prompt_tokens = result.prompt_tokens
        execution.completion_tokens = result.completion_tokens
        execution.total_tokens = result.total_tokens
        execution.cost_usd = result.cost_usd
        execution.duration_ms = max(0, int((time.monotonic() - started_clock) * 1000))
        execution.completed_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(execution)
    except OpenRouterError as exc:
        execution.status = "failed"
        execution.error_code = exc.code[:80]
        execution.duration_ms = max(0, int((time.monotonic() - started_clock) * 1000))
        execution.completed_at = datetime.now(timezone.utc)
        await db.commit()
        logger.warning(
            "incident_triage_failed",
            extra={"incident_id": incident_id_value, "triage_id": execution_id, "error_code": exc.code},
        )
        response_status = 429 if exc.code in {"daily_budget_exceeded", "rate_limited"} else 503
        raise HTTPException(
            status_code=response_status,
            detail={"code": exc.code, "message": exc.message},
        ) from None
    except Exception:
        await db.rollback()
        failed_execution = await db.get(IncidentTriage, execution_id)
        if failed_execution is not None:
            failed_execution.status = "failed"
            failed_execution.error_code = "triage_processing_failed"
            failed_execution.duration_ms = max(0, int((time.monotonic() - started_clock) * 1000))
            failed_execution.completed_at = datetime.now(timezone.utc)
            await db.commit()
        logger.error(
            "incident_triage_processing_failed",
            extra={"incident_id": incident_id_value, "triage_id": execution_id},
        )
        raise HTTPException(
            status_code=503,
            detail={"code": "triage_processing_failed", "message": "Incident triage is temporarily unavailable"},
        ) from None

    logger.info(
        "incident_triage_succeeded",
        extra={"incident_id": incident_id_value, "triage_id": execution_id},
    )
    return execution


@router.get("/{incident_id}/triage", response_model=IncidentTriageRead)
async def retrieve_incident_triage(
    incident_id: Annotated[int, Path(gt=0)],
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> IncidentTriage:
    incident = await _get_visible_incident(db, incident_id, user)
    triage = await db.scalar(
        select(IncidentTriage)
        .where(IncidentTriage.incident_id == incident.id)
        .order_by(IncidentTriage.created_at.desc(), IncidentTriage.id.desc())
    )
    if triage is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "triage_not_found", "message": "No triage result exists for this incident"},
        )
    return triage
