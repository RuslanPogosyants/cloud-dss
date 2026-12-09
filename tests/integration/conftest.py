"""Shared fixtures for real PostgreSQL 16 and Redis 7 integration tests."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from typing import Final

import asyncpg
import pytest
import redis.asyncio as aioredis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.ext.asyncio import create_async_engine

from cloud_dss.adapters.orm import metadata

TEST_PG_ADMIN_DSN: Final[str] = os.environ.get(
    "TEST_PG_ADMIN_DSN",
    "postgresql://cloud_dss:cloud_dss@localhost:5432/postgres",
)
TEST_DATABASE_URL: Final[str] = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://cloud_dss:cloud_dss@localhost:5432/cloud_dss_test",
)
TEST_REDIS_URL: Final[str] = os.environ.get(
    "TEST_REDIS_URL",
    "redis://localhost:6379/1",
)
TEST_DB_NAME: Final[str] = "cloud_dss_test"


async def ensure_test_database_exists() -> None:
    """Create isolated cloud_dss_test database if it does not yet exist."""
    conn = await asyncpg.connect(TEST_PG_ADMIN_DSN)
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", TEST_DB_NAME)
        if not exists:
            await conn.execute(f'CREATE DATABASE "{TEST_DB_NAME}"')
    finally:
        await conn.close()


@pytest.fixture
async def pg_engine() -> AsyncIterator[AsyncEngine]:
    """Provide a clean AsyncEngine pointed strictly at cloud_dss_test with fresh schema."""
    await ensure_test_database_exists()
    engine = create_async_engine(TEST_DATABASE_URL, future=True)
    async with engine.begin() as conn:
        await conn.run_sync(metadata.create_all)
        await conn.execute(
            text(
                "TRUNCATE TABLE processed_events, outbox_events, run_analytics_views, "
                "optimization_run_servers, optimization_runs, decision_scenarios, "
                "server_configurations, users RESTART IDENTITY CASCADE"
            )
        )
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def pg_session_factory(pg_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(pg_engine, expire_on_commit=False)


@pytest.fixture
async def redis_client() -> AsyncIterator[aioredis.Redis]:
    """Provide an isolated Redis DB 1 client flushed before and after each test."""
    client: aioredis.Redis = aioredis.from_url(TEST_REDIS_URL, decode_responses=True)
    await client.flushdb()
    try:
        yield client
    finally:
        await client.flushdb()
        await client.aclose()
