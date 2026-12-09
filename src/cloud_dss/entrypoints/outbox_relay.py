"""Transactional Outbox Relay polling PostgreSQL and publishing to Redis Streams."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Final

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.asyncio import async_sessionmaker

from cloud_dss.adapters.orm import outbox_events_table
from cloud_dss.domain.events import OutboxEnvelope
from cloud_dss.domain.ports import AbstractEventPublisher
from cloud_dss.logging_setup import get_logger
from cloud_dss.service_layer.serialization import as_dict

MAX_BACKOFF_SECONDS: Final[float] = 10.0


class OutboxRelay:
    """Relays pending outbox_events rows to Redis Streams in strict seq_id order."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        publisher: AbstractEventPublisher,
        batch_size: int = 50,
        poll_interval_seconds: float = 0.5,
    ) -> None:
        self._session_factory = session_factory
        self._publisher = publisher
        self._batch_size = batch_size
        self._poll_interval = poll_interval_seconds

    async def run_once(self) -> int:
        """Fetch one locked batch of pending outbox events, publish to Redis, mark published."""
        async with self._session_factory() as session:
            stmt = (
                select(outbox_events_table)
                .where(outbox_events_table.c.status == "pending")
                .order_by(outbox_events_table.c.seq_id.asc())
                .limit(self._batch_size)
                .with_for_update(skip_locked=True)
            )
            rows = (await session.execute(stmt)).mappings().all()
            if not rows:
                await session.rollback()
                return 0

            published_seq_ids: list[int] = []
            try:
                for row in rows:
                    envelope = OutboxEnvelope(
                        seq_id=int(row["seq_id"]),
                        event_id=row["event_id"],
                        event_type=str(row["event_type"]),
                        aggregate_type=str(row["aggregate_type"]),
                        aggregate_id=row["aggregate_id"],
                        owner_id=row["owner_id"],
                        correlation_id=row["correlation_id"],
                        causation_id=row["causation_id"],
                        payload=as_dict(row["payload_json"], "payload_json"),
                        occurred_at=row["created_at"],
                    )
                    await self._publisher.publish(envelope)
                    published_seq_ids.append(envelope.seq_id)
            except (RedisError, OSError):
                if published_seq_ids:
                    await self._mark_published(session, published_seq_ids)
                    await session.commit()
                else:
                    await session.rollback()
                raise

            await self._mark_published(session, published_seq_ids)
            await session.commit()
            return len(published_seq_ids)

    @staticmethod
    async def _mark_published(session: AsyncSession, seq_ids: list[int]) -> None:
        stmt = (
            update(outbox_events_table)
            .where(outbox_events_table.c.seq_id.in_(seq_ids))
            .values(status="published", published_at=datetime.now(UTC))
        )
        await session.execute(stmt)

    async def run_forever(
        self,
        stop_event: asyncio.Event,
        on_heartbeat: Callable[[], None] | None = None,
    ) -> None:
        """Continuously poll outbox_events with exponential backoff on transient broker errors."""
        logger = get_logger()
        backoff = self._poll_interval
        while not stop_event.is_set():
            if on_heartbeat is not None:
                on_heartbeat()
            try:
                count = await self.run_once()
                backoff = self._poll_interval
                if count > 0:
                    continue
            except (RedisError, OSError):
                logger.exception("outbox_relay_publish_failed", extra={"backoff_seconds": backoff})
                await _wait_or_stop(stop_event, backoff)
                backoff = min(MAX_BACKOFF_SECONDS, backoff * 2.0)
                continue
            await _wait_or_stop(stop_event, self._poll_interval)


async def _wait_or_stop(stop_event: asyncio.Event, timeout_seconds: float) -> None:
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=timeout_seconds)
    except TimeoutError:
        return
