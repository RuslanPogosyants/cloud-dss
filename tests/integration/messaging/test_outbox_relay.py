"""Integration tests for Outbox Relay publishing to Redis Streams in seq_id order."""

from __future__ import annotations

from uuid import UUID
from uuid import uuid4

import pytest
import redis.asyncio as aioredis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.asyncio import async_sessionmaker

from cloud_dss.adapters.orm import outbox_events_table
from cloud_dss.adapters.redis_streams import EVENT_STREAM_KEY
from cloud_dss.adapters.redis_streams import RedisStreamEventPublisher
from cloud_dss.domain.events import OutboxEnvelope
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.model import ServerSpecUpdate
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.entrypoints.outbox_relay import OutboxRelay
from cloud_dss.service_layer.sqlalchemy_uow import SqlAlchemyUnitOfWork


class _FailingPublisher:
    async def publish(self, event: OutboxEnvelope) -> str:
        raise OSError("Simulated Redis outage")

    async def notify_sse(self, owner_id: UUID, payload: dict[str, object]) -> None:
        return None


@pytest.mark.integration
async def test_outbox_relay_publishes_pending_events_in_seq_order_and_marks_published(
    pg_engine: AsyncEngine,
    redis_client: aioredis.Redis,
) -> None:
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(pg_engine, expire_on_commit=False)
    server = ServerConfiguration(
        id=uuid4(),
        provider="Selectel",
        name="sel-relay",
        region="ru-1",
        is_fz152_compliant=True,
        specs=CriteriaVector(20_000.0, 4, 16, 250, 99.95, 10.0, 5.0, 8),
    )
    async with SqlAlchemyUnitOfWork(factory) as uow:
        await uow.servers.add(server)
        await uow.commit()

    async with SqlAlchemyUnitOfWork(factory) as uow:
        loaded = await uow.servers.get(server.id)
        assert loaded is not None
        loaded.update_specs(
            ServerSpecUpdate(
                "Selectel", "sel-relay", "ru-1", True, CriteriaVector(24_000.0, 4, 16, 250, 99.95, 10.0, 5.0, 8)
            ),
            correlation_id=uuid4(),
        )
        loaded.archive(correlation_id=uuid4())
        await uow.servers.save(loaded, expected_version=1)
        await uow.commit()

    publisher = RedisStreamEventPublisher(redis_client)
    relay = OutboxRelay(session_factory=factory, publisher=publisher, batch_size=50)

    published_count = await relay.run_once()
    assert published_count == 2
    assert await relay.run_once() == 0

    stream_entries = await redis_client.xrange(EVENT_STREAM_KEY, "-", "+")
    assert len(stream_entries) == 2
    assert stream_entries[0][1]["event_type"] == "ServerConfigurationChanged"
    assert stream_entries[1][1]["event_type"] == "ServerConfigurationArchived"
    assert int(stream_entries[0][1]["seq_id"]) < int(stream_entries[1][1]["seq_id"])

    async with pg_engine.connect() as conn:
        rows = (await conn.execute(select(outbox_events_table))).mappings().all()
    assert all(r["status"] == "published" and r["published_at"] is not None for r in rows)


@pytest.mark.integration
async def test_outbox_relay_leaves_events_pending_when_redis_unavailable(
    pg_engine: AsyncEngine,
) -> None:
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(pg_engine, expire_on_commit=False)
    server = ServerConfiguration(
        id=uuid4(),
        provider="VK Cloud",
        name="vk-fail",
        region="ru-msk",
        is_fz152_compliant=True,
        specs=CriteriaVector(20_000.0, 4, 16, 250, 99.95, 10.0, 5.0, 8),
    )
    async with SqlAlchemyUnitOfWork(factory) as uow:
        await uow.servers.add(server)
        await uow.commit()
    async with SqlAlchemyUnitOfWork(factory) as uow:
        loaded = await uow.servers.get(server.id)
        assert loaded is not None
        loaded.archive(correlation_id=uuid4())
        await uow.servers.save(loaded, expected_version=1)
        await uow.commit()

    relay = OutboxRelay(session_factory=factory, publisher=_FailingPublisher(), batch_size=50)

    with pytest.raises(OSError, match="Simulated Redis outage"):
        await relay.run_once()

    async with pg_engine.connect() as conn:
        rows = (await conn.execute(select(outbox_events_table))).mappings().all()
    assert len(rows) == 1
    assert rows[0]["status"] == "pending"
