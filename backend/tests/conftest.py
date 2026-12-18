import asyncio
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy import select
from sqlalchemy.pool import NullPool

from app import models  # noqa: F401
from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models import User

test_database_name = os.getenv("AUTOFIX_TEST_DATABASE", "autofix_ops_test")
test_url = make_url(settings.database_url).set(database=test_database_name)
engine = create_async_engine(test_url, poolclass=NullPool)
TestSession = async_sessionmaker(engine, expire_on_commit=False)


async def reset_tables():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)


async def override_get_db():
    async with TestSession() as session:
        yield session


@pytest.fixture
def client():
    asyncio.run(reset_tables())
    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def assign_role():
    def assign(user_id: int, role: str) -> None:
        async def update_role():
            async with TestSession() as session:
                user = await session.scalar(select(User).where(User.id == user_id))
                user.role = role
                await session.commit()

        asyncio.run(update_role())

    return assign


@pytest.fixture
def create_account(client, assign_role):
    def create(role: str = "viewer", email: str = "person@example.com"):
        password = "SecureTestPassword!2026"
        registered = client.post(
            "/auth/register", json={"email": email, "password": password}
        )
        assert registered.status_code == 201, registered.text
        user = registered.json()
        if role != "viewer":
            assign_role(user["id"], role)
        logged_in = client.post(
            "/auth/login", json={"email": email, "password": password}
        )
        assert logged_in.status_code == 200, logged_in.text
        return user, password, logged_in.json()["access_token"]

    return create


@pytest.fixture
def developer_client(client, create_account):
    _, _, token = create_account("developer", "developer@example.com")
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client
