import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app import models  # noqa: F401
from app.config import settings
from app.database import Base, get_db
from app.main import app

test_url = make_url(settings.database_url).set(database="autofix_ops_test")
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
    yield TestClient(app)
    app.dependency_overrides.clear()