import hashlib
import hmac
import json
import logging
import re
from datetime import datetime, timezone
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.github_client import GitHubAPIError, GitHubClient
from app.log_redaction import redact_secrets
from app.models import (
    ConnectedRepository,
    Incident,
    IncidentIngestion,
    User,
    WebhookDelivery,
)
from app.repositories import get_github_client
from app.schemas import GitHubWorkflowRunEvent, IngestionResult
from app.security import require_roles

router = APIRouter(tags=["incident ingestion"])
logger = logging.getLogger(__name__)
MAX_WEBHOOK_BYTES = 1_000_000
MAX_MANUAL_LOG_BYTES = 1_000_000
_SHA256_SIGNATURE = re.compile(r"^sha256=[0-9a-fA-F]{64}$")


def _error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message},
    )


async def _read_limited_body(request: Request, max_bytes: int) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > max_bytes:
                raise _error(413, "payload_too_large", "Request body exceeds the size limit")
        except ValueError:
            raise _error(400, "invalid_content_length", "Invalid Content-Length header") from None

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > max_bytes:
            raise _error(413, "payload_too_large", "Request body exceeds the size limit")
        body.extend(chunk)
    return bytes(body)


def _verify_github_signature(body: bytes, signature: str | None) -> None:
    secret = settings.github_webhook_secret
    if secret is None:
        raise _error(503, "webhook_not_configured", "GitHub webhook is not configured")
    if signature is None or _SHA256_SIGNATURE.fullmatch(signature) is None:
        raise _error(401, "invalid_webhook_signature", "Webhook signature is invalid")
    expected = "sha256=" + hmac.new(
        secret.get_secret_value().encode("utf-8"), body, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, signature.lower()):
        raise _error(401, "invalid_webhook_signature", "Webhook signature is invalid")


async def _store_delivery(
    db: AsyncSession,
    delivery_id: str,
    event_type: str,
    action: str | None,
    processing_status: str,
) -> IngestionResult:
    db.add(
        WebhookDelivery(
            delivery_id=delivery_id,
            event_type=event_type,
            action=action,
            processing_status=processing_status,
            processed_at=datetime.now(timezone.utc),
        )
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        return IngestionResult(status="duplicate")
    return IngestionResult(
        status="duplicate" if processing_status.startswith("duplicate") else "ignored"
    )


async def _record_conflict(
    db: AsyncSession,
    delivery_id: str,
    event_type: str,
    action: str,
    workflow_run_id: int,
    run_attempt: int,
) -> IngestionResult:
    await db.rollback()
    existing_delivery = await db.scalar(
        select(WebhookDelivery.id).where(WebhookDelivery.delivery_id == delivery_id)
    )
    if existing_delivery is not None:
        return IngestionResult(status="duplicate")
    existing_run = await db.scalar(
        select(IncidentIngestion.id).where(
            IncidentIngestion.workflow_run_id == workflow_run_id,
            IncidentIngestion.run_attempt == run_attempt,
        )
    )
    if existing_run is not None:
        return await _store_delivery(
            db, delivery_id, event_type, action, "duplicate_workflow_run"
        )
    raise _error(409, "webhook_conflict", "Webhook delivery could not be recorded")


@router.post("/webhooks/github", response_model=IngestionResult)
async def receive_github_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
    github: GitHubClient = Depends(get_github_client),
) -> IngestionResult:
    if settings.github_webhook_secret is None:
        raise _error(503, "webhook_not_configured", "GitHub webhook is not configured")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise _error(415, "unsupported_media_type", "GitHub webhook must use application/json")

    body = await _read_limited_body(request, MAX_WEBHOOK_BYTES)
    _verify_github_signature(body, request.headers.get("x-hub-signature-256"))

    delivery_id = request.headers.get("x-github-delivery", "")
    event_type = request.headers.get("x-github-event", "")
    try:
        UUID(delivery_id)
    except (ValueError, AttributeError):
        raise _error(400, "invalid_delivery_id", "GitHub delivery ID is invalid") from None
    if not event_type or len(event_type) > 100:
        raise _error(400, "invalid_event_type", "GitHub event type is invalid")

    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise _error(400, "invalid_webhook_payload", "Webhook payload is invalid JSON") from None
    if not isinstance(payload, dict):
        raise _error(400, "invalid_webhook_payload", "Webhook payload must be a JSON object")

    existing = await db.scalar(
        select(WebhookDelivery.id).where(WebhookDelivery.delivery_id == delivery_id)
    )
    if existing is not None:
        await db.rollback()
        return IngestionResult(status="duplicate")

    action = payload.get("action")
    if action is not None and (not isinstance(action, str) or len(action) > 100):
        raise _error(400, "invalid_webhook_payload", "Webhook action is invalid")

    if event_type != "workflow_run":
        return await _store_delivery(db, delivery_id, event_type, action, "ignored_event")

    try:
        event = GitHubWorkflowRunEvent.model_validate(payload)
    except ValidationError:
        raise _error(400, "invalid_workflow_payload", "Workflow run payload is invalid") from None

    run = event.workflow_run
    if event.action != "completed" or run.conclusion != "failure":
        return await _store_delivery(
            db, delivery_id, event_type, event.action, "ignored_workflow_run"
        )

    connected_repository = await db.scalar(
        select(ConnectedRepository)
        .where(ConnectedRepository.github_repo_id == event.repository.id)
        .order_by(ConnectedRepository.id)
    )
    if connected_repository is None:
        return await _store_delivery(
            db, delivery_id, event_type, event.action, "unconnected_repository"
        )

    existing_run = await db.scalar(
        select(IncidentIngestion.id).where(
            IncidentIngestion.workflow_run_id == run.id,
            IncidentIngestion.run_attempt == run.run_attempt,
        )
    )
    if existing_run is not None:
        return await _store_delivery(
            db, delivery_id, event_type, event.action, "duplicate_workflow_run"
        )

    repo_id = connected_repository.id
    github_repo_id = connected_repository.github_repo_id
    repo_full_name = redact_secrets(connected_repository.full_name)
    repo_html_url = redact_secrets(connected_repository.html_url).rstrip("/")
    owner_id = connected_repository.connected_by_id
    owner_login = connected_repository.owner_login
    repo_name = connected_repository.name
    await db.rollback()

    workflow_id = run.workflow_id or (event.workflow.id if event.workflow else None)
    raw_workflow_name = (event.workflow.name if event.workflow else None) or run.name or "Workflow"
    workflow_name = redact_secrets(raw_workflow_name)
    raw_workflow_path = event.workflow.path if event.workflow else None
    workflow_path = redact_secrets(raw_workflow_path) if raw_workflow_path else None
    raw_branch = run.head_branch
    safe_branch = redact_secrets(raw_branch)[:255]
    failure_metadata: dict[str, Any] = {
        "action": event.action,
        "status": run.status,
        "conclusion": run.conclusion,
        "event": redact_secrets(run.event) if run.event else None,
        "workflow_url": f"{repo_html_url}/actions/runs/{run.id}",
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "updated_at": run.updated_at.isoformat() if run.updated_at else None,
        "run_started_at": run.run_started_at.isoformat() if run.run_started_at else None,
    }

    raw_log_text: str | None = None
    log_text: str | None = None
    try:
        raw_log_text = await github.get_workflow_logs(owner_login, repo_name, run.id)
        log_text = redact_secrets(raw_log_text)
        failure_metadata["logs_status"] = "downloaded"
    except GitHubAPIError as exc:
        failure_metadata["logs_status"] = "unavailable"
        failure_metadata["logs_error"] = exc.code
    except Exception:
        failure_metadata["logs_status"] = "unavailable"
        failure_metadata["logs_error"] = "log_download_failed"

    workflow_label = workflow_name.replace("\r", " ").replace("\n", " ")[:160]
    title = f"GitHub Actions failure: {workflow_label}"[:200]
    description = (
        f"Workflow run #{run.run_number} failed for {repo_full_name} "
        f"on branch {safe_branch} at commit {run.head_sha}."
    )[:10_000]
    description = redact_secrets(description)
    incident = Incident(
        owner_id=owner_id,
        title=title,
        description=description,
        severity="high",
        status="open",
    )
    delivery = WebhookDelivery(
        delivery_id=delivery_id,
        event_type=event_type,
        action=event.action,
        processing_status="processed",
        processed_at=datetime.now(timezone.utc),
    )
    db.add(incident)
    db.add(delivery)
    try:
        await db.flush()
        db.add(
            IncidentIngestion(
                incident_id=incident.id,
                webhook_delivery_id=delivery.id,
                connected_repository_id=repo_id,
                source_type="github_actions",
                github_repo_id=github_repo_id,
                repository_full_name=repo_full_name[:511],
                workflow_id=workflow_id,
                workflow_name=workflow_name[:255],
                workflow_path=workflow_path[:1024] if workflow_path else None,
                workflow_run_id=run.id,
                workflow_run_number=run.run_number,
                run_attempt=run.run_attempt,
                commit_sha=run.head_sha,
                branch=safe_branch,
                failure_metadata={
                    **failure_metadata,
                    "secret_redactions_applied": (
                        workflow_name != raw_workflow_name
                        or workflow_path != raw_workflow_path
                        or safe_branch != raw_branch
                        or (raw_log_text is not None and log_text != raw_log_text)
                    ),
                },
                redacted_log_text=log_text,
            )
        )
        await db.commit()
    except IntegrityError:
        return await _record_conflict(
            db,
            delivery_id,
            event_type,
            event.action,
            run.id,
            run.run_attempt,
        )

    logger.info(
        "github_workflow_failure_ingested",
        extra={
            "delivery_id": delivery_id,
            "incident_id": incident.id,
            "workflow_run_id": run.id,
            "github_repo_id": github_repo_id,
        },
    )
    return IngestionResult(status="processed", incident_id=incident.id)


@router.post("/incidents/logs", response_model=IngestionResult)
async def ingest_manual_log(
    request: Request,
    user: User = Depends(require_roles("admin", "developer")),
    db: AsyncSession = Depends(get_db),
    title: str | None = Query(default=None, min_length=3, max_length=200),
    severity: str = Query(default="medium", pattern="^(low|medium|high|critical)$"),
    repository_id: int | None = Query(default=None, gt=0),
    incident_id: int | None = Query(default=None, gt=0),
) -> IngestionResult:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "text/plain":
        raise _error(415, "unsupported_media_type", "Manual logs must use text/plain")
    raw = await _read_limited_body(request, MAX_MANUAL_LOG_BYTES)
    if not raw:
        raise _error(422, "empty_log", "Log content is required")
    try:
        original_text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _error(415, "unsupported_log_encoding", "Logs must be UTF-8 text") from None
    safe_text = redact_secrets(original_text)

    connected_repository = None
    if repository_id is not None:
        filters = [ConnectedRepository.id == repository_id]
        if user.role != "admin":
            filters.append(ConnectedRepository.connected_by_id == user.id)
        connected_repository = await db.scalar(
            select(ConnectedRepository).where(*filters)
        )
        if connected_repository is None:
            raise _error(404, "repository_not_found", "Connected repository not found")

    incident = None
    if incident_id is not None:
        filters = [Incident.id == incident_id, Incident.deleted_at.is_(None)]
        if user.role != "admin":
            filters.append(Incident.owner_id == user.id)
        incident = await db.scalar(select(Incident).where(*filters))
        if incident is None:
            raise _error(404, "incident_not_found", "Incident not found")
    else:
        if title is None:
            raise _error(422, "title_required", "A title is required when creating an incident")
        incident = Incident(
            owner_id=user.id,
            title=redact_secrets(title)[:200],
            description=f"Manual log ingestion ({len(raw)} bytes).",
            severity=severity,
            status="open",
        )
        db.add(incident)
        await db.flush()

    repo_values = {}
    if connected_repository is not None:
        repo_values = {
            "connected_repository_id": connected_repository.id,
            "github_repo_id": connected_repository.github_repo_id,
            "repository_full_name": redact_secrets(connected_repository.full_name)[:511],
        }
    db.add(
        IncidentIngestion(
            incident_id=incident.id,
            source_type="manual",
            failure_metadata={
                "uploaded_bytes": len(raw),
                "secret_redactions_applied": safe_text != original_text,
            },
            redacted_log_text=safe_text,
            **repo_values,
        )
    )
    await db.commit()
    logger.info(
        "manual_log_ingested",
        extra={
            "incident_id": incident.id,
            "user_id": user.id,
            "repository_id": connected_repository.id if connected_repository else None,
            "uploaded_bytes": len(raw),
            "redactions_applied": safe_text != original_text,
        },
    )
    return IngestionResult(status="processed", incident_id=incident.id)
