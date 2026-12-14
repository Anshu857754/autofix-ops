from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app import incidents
from app.database import get_db
from app.logging_config import setup_logging

setup_logging()

app = FastAPI(
    title="autofix-ops",
    description="AI-powered Autonomous IT Operations Platform",
    version="0.1.0"
)

app.include_router(incidents.router)


@app.get("/")
def home():
    return {
        "project": "autofix-ops",
        "message": "Welcome to autofix-ops!",
        "status": "running"
    }


@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "service": "autofix-ops"
    }


@app.get("/about")
def about():
    return {
        "name": "autofix-ops",
        "purpose": "Detect, investigate and resolve software incidents",
        "version": "0.1.0"
    }


@app.get("/health/db")
async def database_health(db: AsyncSession = Depends(get_db)):
    await db.execute(text("SELECT 1"))
    return {"database": "connected"}