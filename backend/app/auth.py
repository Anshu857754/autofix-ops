import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Path, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models import User
from app.schemas import AccessToken, UserLogin, UserRead, UserRegister, UserRoleUpdate
from app.security import (
    DUMMY_PASSWORD_HASH,
    create_access_token,
    get_current_user,
    hash_password,
    password_hash,
    require_roles,
    unauthorized,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["authentication"])
logger = logging.getLogger(__name__)


@router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
async def register(
    data: UserRegister,
    db: AsyncSession = Depends(get_db),
) -> User:
    user = User(
        email=str(data.email).lower(),
        hashed_password=await asyncio.to_thread(hash_password, data.password),
        role="viewer",
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "account_unavailable", "message": "An account with this email already exists"},
        ) from None
    await db.refresh(user)
    logger.info("user_registered", extra={"user_id": user.id})
    return user


@router.post("/login", response_model=AccessToken)
async def login(
    data: UserLogin,
    db: AsyncSession = Depends(get_db),
) -> AccessToken:
    user = await db.scalar(select(User).where(User.email == str(data.email).lower()))
    hash_to_check = user.hashed_password if user is not None else DUMMY_PASSWORD_HASH
    password_valid = await asyncio.to_thread(verify_password, data.password, hash_to_check)
    if user is None or not user.is_active or not password_valid:
        logger.warning("user_login_rejected")
        raise unauthorized()

    token = create_access_token(user.id)
    logger.info("user_login_succeeded", extra={"user_id": user.id})
    return AccessToken(
        access_token=token,
        expires_in=60 * settings.access_token_expire_minutes,
    )


@router.get("/me", response_model=UserRead)
async def current_user(user: User = Depends(get_current_user)) -> User:
    return user


@router.patch("/users/{user_id}/role", response_model=UserRead)
async def update_user_role(
    user_id: int = Path(gt=0),
    data: UserRoleUpdate = ...,
    actor: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
) -> User:
    user = await db.scalar(select(User).where(User.id == user_id))
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "user_not_found", "message": "User not found"},
        )
    if user.id == actor.id and data.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "cannot_demote_self", "message": "An administrator cannot remove their own admin role"},
        )

    user.role = data.role
    await db.commit()
    await db.refresh(user)
    logger.info(
        "user_role_updated",
        extra={"user_id": user.id, "role": user.role, "actor_id": actor.id},
    )
    return user
