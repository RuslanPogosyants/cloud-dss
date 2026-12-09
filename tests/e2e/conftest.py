"""E2E fixtures running FastAPI ASGI + real PostgreSQL + Redis + in-process Relay/Worker."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
import pytest
from sqlalchemy import text

from cloud_dss.adapters.orm import metadata
from cloud_dss.bootstrap import AppContainer
from cloud_dss.bootstrap import create_container
from cloud_dss.config import Settings
from cloud_dss.entrypoints.api.app import create_app
from cloud_dss.entrypoints.outbox_relay import OutboxRelay
from cloud_dss.entrypoints.seed import seed_database
from cloud_dss.entrypoints.worker import StreamEventConsumer
from tests.integration.conftest import TEST_DATABASE_URL
from tests.integration.conftest import TEST_REDIS_URL
from tests.integration.conftest import ensure_test_database_exists


@dataclass(slots=True)
class E2EHarness:
    """Running FastAPI app with real DB/Redis and deterministic pump helper for Relay+Worker."""

    client: httpx.AsyncClient
    container: AppContainer
    relay: OutboxRelay
    consumer: StreamEventConsumer

    async def pump_background_once(self) -> tuple[int, int]:
        """Deterministically run one OutboxRelay + StreamEventConsumer cycle without sleep."""
        relayed = await self.relay.run_once()
        consumed = await self.consumer.run_once(block_ms=10)
        return relayed, consumed


@pytest.fixture
async def e2e_harness() -> AsyncIterator[E2EHarness]:
    """Provide isolated FastAPI ASGI app backed by cloud_dss_test and Redis DB 1."""
    await ensure_test_database_exists()
    settings = Settings(
        app_env="test",
        database_url=TEST_DATABASE_URL,
        redis_url=TEST_REDIS_URL,
        jwt_secret="e2e-test-jwt-secret-key-at-least-32-characters-long",
        cookie_secure=False,
        allowed_origins="http://testserver,http://localhost:8000",
        seed_demo_users=True,
    )
    container = create_container(settings)
    async with container.db_engine.begin() as conn:
        await conn.run_sync(metadata.create_all)
        await conn.execute(
            text(
                "TRUNCATE TABLE processed_events, outbox_events, run_analytics_views, "
                "optimization_run_servers, optimization_runs, decision_scenarios, "
                "server_configurations, users RESTART IDENTITY CASCADE"
            )
        )
    await container.redis_client.flushdb()
    await seed_database(container.db_engine, settings)

    app = create_app(settings=settings, container=container)
    relay = OutboxRelay(container.session_factory, container.event_publisher)
    consumer = StreamEventConsumer(
        session_factory=container.session_factory,
        publisher=container.event_publisher,
        worker_bus=container.worker_bus,
        consumer_group="e2e_worker_group",
        consumer_name="e2e-worker-1",
    )
    await consumer.ensure_ready()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield E2EHarness(client=client, container=container, relay=relay, consumer=consumer)

    await container.redis_client.flushdb()
    await container.close()


async def drain_worker_events(harness: E2EHarness, max_rounds: int = 5) -> None:
    """Drain all pending Outbox and Stream messages deterministically."""
    for _ in range(max_rounds):
        relayed, consumed = await harness.pump_background_once()
        if relayed == 0 and consumed == 0:
            break
        await asyncio.sleep(0)
