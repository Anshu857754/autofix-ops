import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Incident, User
from app.security import get_current_user, require_roles
from app.schemas import (
    IncidentCreate,
    IncidentOwnerUpdate,
    IncidentPage,
    IncidentRead,
    IncidentUpdate,
)

router = APIRouter(prefix="/incidents", tags=["incidents"])
logger = logging.getLogger(__name__)

ALLOWED_TRANSITIONS = {
    "open": {"investigating"},
    "investigating": {"resolved"},
    "resolved": {"investigating", "closed"},
    "closed": set(),
}


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={"code": "incident_not_found", "message": "Incident not found"},
    )


async def _get_active_incident(
    db: AsyncSession, incident_id: int, user: User
) -> Incident:
    filters = [Incident.id == incident_id, Incident.deleted_at.is_(None)]
    if user.role != "admin":
        filters.append(Incident.owner_id == user.id)
    result = await db.execute(select(Incident).where(*filters))
    incident = result.scalar_one_or_none()
    if incident is None:
        raise _not_found()
    return incident


@router.post("", response_model=IncidentRead, status_code=status.HTTP_201_CREATED)
async def create_incident(
    data: IncidentCreate,
    user: User = Depends(require_roles("admin", "developer")),
    db: AsyncSession = Depends(get_db),
) -> Incident:
    incident = Incident(**data.model_dump(), owner_id=user.id)
    db.add(incident)
    await db.commit()
    await db.refresh(incident)
    logger.info(
        "incident_created",
        extra={"incident_id": incident.id, "owner_id": user.id},
    )
    return incident


@router.get("", response_model=IncidentPage)
async def list_incidents(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    severity: str | None = Query(
        default=None, pattern="^(low|medium|high|critical)$"
    ),
    incident_status: str | None = Query(
        default=None,
        alias="status",
        pattern="^(open|investigating|resolved|closed)$",
    ),
    search: str | None = Query(
        default=None, min_length=1, max_length=200, pattern=r".*\S.*"
    ),
) -> IncidentPage:
    filters = [Incident.deleted_at.is_(None)]
    if user.role != "admin":
        filters.append(Incident.owner_id == user.id)
    if severity is not None:
        filters.append(Incident.severity == severity)
    if incident_status is not None:
        filters.append(Incident.status == incident_status)
    if search is not None:
        search_term = f"%{search.strip()}%"
        filters.append(
            or_(
                Incident.title.ilike(search_term),
                Incident.description.ilike(search_term),
            )
        )

    total = await db.scalar(select(func.count()).select_from(Incident).where(*filters))
    result = await db.execute(
        select(Incident)
        .where(*filters)
        .order_by(Incident.id.desc())
        .offset(offset)
        .limit(limit)
    )
    items = result.scalars().all()
    logger.info(
        "incidents_listed",
        extra={"result_count": len(items), "total": total, "offset": offset},
    )
    return IncidentPage(items=items, total=total or 0, limit=limit, offset=offset)


@router.get("/{incident_id}", response_model=IncidentRead)
async def get_incident(
    incident_id: Annotated[int, Path(gt=0)],
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Incident:
    incident = await _get_active_incident(db, incident_id, user)
    logger.info("incident_retrieved", extra={"incident_id": incident_id})
    return incident


@router.patch("/{incident_id}", response_model=IncidentRead)
async def update_incident(
    incident_id: Annotated[int, Path(gt=0)],
    data: IncidentUpdate,
    user: User = Depends(require_roles("admin", "developer")),
    db: AsyncSession = Depends(get_db),
) -> Incident:
    incident = await _get_active_incident(db, incident_id, user)
    update_data = data.model_dump(exclude_unset=True)

    if not update_data:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "empty_update", "message": "At least one field is required"},
        )
    if any(value is None for value in update_data.values()):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "null_update", "message": "Updated fields cannot be null"},
        )

    next_status = update_data.get("status")
    if next_status is not None and next_status != incident.status:
        if next_status not in ALLOWED_TRANSITIONS[incident.status]:
            logger.warning(
                "incident_transition_rejected",
                extra={
                    "incident_id": incident_id,
                    "current_status": incident.status,
                    "requested_status": next_status,
                },
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "invalid_status_transition",
                    "message": f"Cannot transition incident from {incident.status} to {next_status}",
                },
            )

    for field, value in update_data.items():
        setattr(incident, field, value)
    await db.commit()
    await db.refresh(incident)
    logger.info(
        "incident_updated",
        extra={"incident_id": incident.id, "updated_fields": sorted(update_data)},
    )
    return incident


@router.delete("/{incident_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_incident(
    incident_id: Annotated[int, Path(gt=0)],
    user: User = Depends(require_roles("admin", "developer")),
    db: AsyncSession = Depends(get_db),
) -> Response:
    incident = await _get_active_incident(db, incident_id, user)
    incident.deleted_at = func.now()
    await db.commit()
    logger.info("incident_soft_deleted", extra={"incident_id": incident_id})
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/{incident_id}/owner", response_model=IncidentRead)
async def transfer_incident_owner(
    incident_id: Annotated[int, Path(gt=0)],
    data: IncidentOwnerUpdate,
    actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> Incident:
    incident = await _get_active_incident(db, incident_id, actor)
    owner = await db.scalar(
        select(User).where(User.id == data.owner_id, User.is_active.is_(True))
    )
    if owner is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "user_not_found", "message": "Active user not found"},
        )

    incident.owner_id = owner.id
    await db.commit()
    await db.refresh(incident)
    logger.info(
        "incident_owner_updated",
        extra={
            "incident_id": incident.id,
            "owner_id": owner.id,
            "actor_id": actor.id,
        },
    )
    return incident
