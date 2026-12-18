import logging
from datetime import datetime
from typing import Annotated, Any, AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.github_client import GitHubAPIError, GitHubClient
from app.models import ConnectedRepository, User
from app.schemas import (
    BranchRead,
    CommitRead,
    RepositoryConnect,
    RepositoryOwnerUpdate,
    RepositoryPage,
    RepositoryRead,
    SourceFileRead,
)
from app.security import get_current_user, require_roles

router = APIRouter(prefix="/repositories", tags=["repositories"])
logger = logging.getLogger(__name__)


async def get_github_client() -> AsyncIterator[GitHubClient]:
    client = GitHubClient()
    try:
        yield client
    finally:
        await client.aclose()


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={"code": "repository_not_found", "message": "Connected repository not found"},
    )


async def _get_connected_repository(
    db: AsyncSession, repository_id: int, user: User
) -> ConnectedRepository:
    filters = [ConnectedRepository.id == repository_id]
    if user.role != "admin":
        filters.append(ConnectedRepository.connected_by_id == user.id)
    repository = await db.scalar(select(ConnectedRepository).where(*filters))
    if repository is None:
        raise _not_found()
    return repository


def _metadata_values(metadata: dict[str, Any]) -> dict[str, Any]:
    owner = metadata.get("owner")
    github_id = metadata.get("id")
    full_name = metadata.get("full_name")
    name = metadata.get("name")
    owner_login = owner.get("login") if isinstance(owner, dict) else None
    default_branch = metadata.get("default_branch")
    html_url = metadata.get("html_url")
    if (
        not isinstance(github_id, int)
        or not isinstance(full_name, str)
        or not isinstance(name, str)
        or not isinstance(owner_login, str)
        or not isinstance(default_branch, str)
        or not isinstance(html_url, str)
    ):
        raise GitHubAPIError(
            502, "github_invalid_response", "GitHub returned incomplete repository metadata"
        )
    return {
        "github_repo_id": github_id,
        "owner_login": owner_login,
        "name": name,
        "full_name": full_name,
        "html_url": html_url,
        "description": metadata.get("description"),
        "default_branch": default_branch,
        "visibility": metadata.get("visibility") or ("private" if metadata.get("private") else "public"),
        "is_private": bool(metadata.get("private", False)),
        "is_archived": bool(metadata.get("archived", False)),
    }


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


@router.post("", response_model=RepositoryRead, status_code=status.HTTP_201_CREATED)
async def connect_repository(
    data: RepositoryConnect,
    user: User = Depends(require_roles("admin", "developer")),
    db: AsyncSession = Depends(get_db),
    github: GitHubClient = Depends(get_github_client),
) -> ConnectedRepository:
    metadata = await github.get_repository(data.owner, data.name)
    values = _metadata_values(metadata)
    existing = await db.scalar(
        select(ConnectedRepository).where(
            ConnectedRepository.connected_by_id == user.id,
            ConnectedRepository.github_repo_id == values["github_repo_id"],
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "repository_already_connected", "message": "Repository is already connected"},
        )

    repository = ConnectedRepository(connected_by_id=user.id, **values)
    db.add(repository)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "repository_already_connected", "message": "Repository is already connected"},
        ) from None
    await db.refresh(repository)
    logger.info(
        "github_repository_connected",
        extra={"repository_id": repository.id, "user_id": user.id},
    )
    return repository


@router.get("", response_model=RepositoryPage)
async def list_repositories(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> RepositoryPage:
    filters = []
    if user.role != "admin":
        filters.append(ConnectedRepository.connected_by_id == user.id)
    total = await db.scalar(
        select(func.count()).select_from(ConnectedRepository).where(*filters)
    )
    result = await db.execute(
        select(ConnectedRepository)
        .where(*filters)
        .order_by(ConnectedRepository.id.desc())
        .offset(offset)
        .limit(limit)
    )
    items = result.scalars().all()
    return RepositoryPage(items=items, total=total or 0, limit=limit, offset=offset)


@router.get("/{repository_id}", response_model=RepositoryRead)
async def get_repository(
    repository_id: Annotated[int, Path(gt=0)],
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    github: GitHubClient = Depends(get_github_client),
) -> ConnectedRepository:
    repository = await _get_connected_repository(db, repository_id, user)
    metadata = await github.get_repository(repository.owner_login, repository.name)
    for field, value in _metadata_values(metadata).items():
        setattr(repository, field, value)
    await db.commit()
    await db.refresh(repository)
    return repository


@router.delete("/{repository_id}", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_repository(
    repository_id: Annotated[int, Path(gt=0)],
    user: User = Depends(require_roles("admin", "developer")),
    db: AsyncSession = Depends(get_db),
) -> None:
    repository = await _get_connected_repository(db, repository_id, user)
    await db.delete(repository)
    await db.commit()
    logger.info(
        "github_repository_disconnected",
        extra={"repository_id": repository_id, "user_id": user.id},
    )


@router.patch("/{repository_id}/owner", response_model=RepositoryRead)
async def assign_repository_owner(
    repository_id: Annotated[int, Path(gt=0)],
    data: RepositoryOwnerUpdate,
    actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> ConnectedRepository:
    repository = await _get_connected_repository(db, repository_id, actor)
    new_owner = await db.scalar(
        select(User).where(
            User.id == data.connected_by_id,
            User.is_active.is_(True),
        )
    )
    if new_owner is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "user_not_found", "message": "Active user not found"},
        )
    repository.connected_by_id = new_owner.id
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "repository_already_connected",
                "message": "The user already has this repository connected",
            },
        ) from None
    await db.refresh(repository)
    logger.info(
        "github_repository_owner_updated",
        extra={"repository_id": repository.id, "user_id": new_owner.id, "actor_id": actor.id},
    )
    return repository


@router.get("/{repository_id}/branches", response_model=list[BranchRead])
async def list_branches(
    repository_id: Annotated[int, Path(gt=0)],
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    github: GitHubClient = Depends(get_github_client),
    per_page: int = Query(default=30, ge=1, le=100),
    page: int = Query(default=1, ge=1),
) -> list[BranchRead]:
    repository = await _get_connected_repository(db, repository_id, user)
    branches = await github.get_branches(
        repository.owner_login, repository.name, per_page, page
    )
    try:
        return [
            BranchRead(
                name=branch["name"],
                commit_sha=branch["commit"]["sha"],
                protected=bool(branch.get("protected", False)),
            )
            for branch in branches
        ]
    except (KeyError, TypeError):
        raise GitHubAPIError(
            502, "github_invalid_response", "GitHub returned invalid branch data"
        ) from None


@router.get("/{repository_id}/commits", response_model=list[CommitRead])
async def list_commits(
    repository_id: Annotated[int, Path(gt=0)],
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    github: GitHubClient = Depends(get_github_client),
    branch: str | None = Query(default=None, min_length=1, max_length=255),
    per_page: int = Query(default=30, ge=1, le=100),
    page: int = Query(default=1, ge=1),
) -> list[CommitRead]:
    repository = await _get_connected_repository(db, repository_id, user)
    commits = await github.get_commits(
        repository.owner_login,
        repository.name,
        branch or repository.default_branch,
        per_page,
        page,
    )
    try:
        return [
            CommitRead(
                sha=commit["sha"],
                html_url=commit["html_url"],
                message=commit["commit"]["message"],
                author=(commit["commit"].get("author") or {}).get("name"),
                committed_at=_parse_datetime(
                    (commit["commit"].get("author") or {}).get("date")
                ),
            )
            for commit in commits
        ]
    except (KeyError, TypeError):
        raise GitHubAPIError(
            502, "github_invalid_response", "GitHub returned invalid commit data"
        ) from None


@router.get("/{repository_id}/contents", response_model=SourceFileRead)
async def get_source_file(
    repository_id: Annotated[int, Path(gt=0)],
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    github: GitHubClient = Depends(get_github_client),
    path: str = Query(min_length=1, max_length=1024),
    ref: str | None = Query(default=None, min_length=1, max_length=255),
) -> SourceFileRead:
    if (
        path.startswith("/")
        or "\\" in path
        or "\x00" in path
        or any(part in {"", ".", ".."} for part in path.split("/"))
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "invalid_file_path", "message": "A repository-relative file path is required"},
        )
    repository = await _get_connected_repository(db, repository_id, user)
    contents = await github.get_source_file(
        repository.owner_login, repository.name, path, ref
    )
    return SourceFileRead(**contents)
