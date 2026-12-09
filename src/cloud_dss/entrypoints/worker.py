"""Async DSS Worker supervising Outbox Relay and Redis Stream Consumer under TaskGroup."""

from __future__ import annotations

import asyncio
import json
import signal
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Final
from uuid import UUID

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.asyncio import async_sessionmaker

from cloud_dss.adapters.orm import processed_events_table
from cloud_dss.adapters.redis_streams import RedisStreamEventPublisher
from cloud_dss.adapters.redis_streams import StreamMessage
from cloud_dss.bootstrap import create_container
from cloud_dss.config import Settings
from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.events import DomainEvent
from cloud_dss.domain.events import OptimizationCompleted
from cloud_dss.domain.events import ParetoDominanceRestored
from cloud_dss.domain.events import ScenarioConfigurationUpdated
from cloud_dss.domain.events import ScenarioInfeasibleDetected
from cloud_dss.domain.events import ScenarioInvalidatedByCatalogChange
from cloud_dss.domain.events import ServerConfigurationArchived
from cloud_dss.domain.events import ServerConfigurationChanged
from cloud_dss.domain.events import UserProfileUpdated
from cloud_dss.domain.exceptions import ValidationError
from cloud_dss.domain.value_objects import ParetoDelta
from cloud_dss.entrypoints.outbox_relay import OutboxRelay
from cloud_dss.logging_setup import configure_logging
from cloud_dss.logging_setup import get_logger
from cloud_dss.service_layer.message_bus import MessageBus
from cloud_dss.service_layer.serialization import as_dict
from cloud_dss.service_layer.serialization import as_float
from cloud_dss.service_layer.serialization import as_int
from cloud_dss.service_layer.serialization import as_list
from cloud_dss.service_layer.serialization import as_str
from cloud_dss.service_layer.sqlalchemy_uow import SqlAlchemyUnitOfWork

AUTOCLAIM_INTERVAL_TICKS: Final[int] = 10
AUTOCLAIM_MIN_IDLE_MS: Final[int] = 15_000


def deserialize_stream_event(fields: dict[str, str]) -> DomainEvent:
    """Reconstruct a typed DomainEvent from Redis Stream message fields."""
    event_type = fields["event_type"]
    event_id = UUID(fields["event_id"])
    correlation_id = UUID(fields["correlation_id"])
    aggregate_type = fields["aggregate_type"]
    aggregate_id = UUID(fields["aggregate_id"])
    owner_id = UUID(fields["owner_id"]) if fields.get("owner_id") else None
    causation_id = UUID(fields["causation_id"]) if fields.get("causation_id") else None
    occurred_at = datetime.fromisoformat(fields["occurred_at"])
    payload = as_dict(json.loads(fields.get("payload_json", "{}")), "payload_json")

    if event_type == "OptimizationCompleted":
        return OptimizationCompleted(
            event_id=event_id,
            correlation_id=correlation_id,
            causation_id=causation_id,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            owner_id=owner_id,
            occurred_at=occurred_at,
            run_id=UUID(as_str(payload["run_id"], "run_id")),
            scenario_id=UUID(as_str(payload["scenario_id"], "scenario_id")),
            lambda_value=as_float(payload.get("lambda_value", 0.0), "lambda_value"),
        )
    if event_type == "ParetoDominanceRestored":
        delta_raw = as_dict(payload["pareto_delta"], "pareto_delta")
        improved_raw = as_dict(delta_raw.get("improved_criteria", {}), "improved_criteria")
        improved: dict[CriterionKey, tuple[float, float]] = {}
        for k, pair_obj in improved_raw.items():
            pair = as_list(pair_obj, f"improved.{k}")
            if len(pair) == 2:
                improved[CriterionKey(k)] = (as_float(pair[0], f"{k}[0]"), as_float(pair[1], f"{k}[1]"))
        delta = ParetoDelta(
            phase1_lambda=as_float(delta_raw["phase1_lambda"], "phase1_lambda"),
            phase2_lambda=as_float(delta_raw["phase2_lambda"], "phase2_lambda"),
            phase1_weighted_sum=as_float(delta_raw["phase1_weighted_sum"], "phase1_weighted_sum"),
            phase2_weighted_sum=as_float(delta_raw["phase2_weighted_sum"], "phase2_weighted_sum"),
            improved_criteria=improved,
        )
        return ParetoDominanceRestored(
            event_id=event_id,
            correlation_id=correlation_id,
            causation_id=causation_id,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            owner_id=owner_id,
            occurred_at=occurred_at,
            run_id=UUID(as_str(payload["run_id"], "run_id")),
            scenario_id=UUID(as_str(payload["scenario_id"], "scenario_id")),
            pareto_delta=delta,
        )
    if event_type == "ScenarioInfeasibleDetected":
        return ScenarioInfeasibleDetected(
            event_id=event_id,
            correlation_id=correlation_id,
            causation_id=causation_id,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            owner_id=owner_id,
            occurred_at=occurred_at,
            run_id=UUID(as_str(payload["run_id"], "run_id")),
            scenario_id=UUID(as_str(payload["scenario_id"], "scenario_id")),
        )
    if event_type == "ServerConfigurationChanged":
        return ServerConfigurationChanged(
            event_id=event_id,
            correlation_id=correlation_id,
            causation_id=causation_id,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            owner_id=owner_id,
            occurred_at=occurred_at,
            server_id=UUID(as_str(payload["server_id"], "server_id")),
            new_version_number=as_int(payload["new_version_number"], "new_version_number"),
        )
    if event_type == "ServerConfigurationArchived":
        return ServerConfigurationArchived(
            event_id=event_id,
            correlation_id=correlation_id,
            causation_id=causation_id,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            owner_id=owner_id,
            occurred_at=occurred_at,
            server_id=UUID(as_str(payload["server_id"], "server_id")),
            new_version_number=as_int(payload["new_version_number"], "new_version_number"),
        )
    if event_type == "ScenarioConfigurationUpdated":
        return ScenarioConfigurationUpdated(
            event_id=event_id,
            correlation_id=correlation_id,
            causation_id=causation_id,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            owner_id=owner_id,
            occurred_at=occurred_at,
            scenario_id=UUID(as_str(payload["scenario_id"], "scenario_id")),
        )
    if event_type == "ScenarioInvalidatedByCatalogChange":
        return ScenarioInvalidatedByCatalogChange(
            event_id=event_id,
            correlation_id=correlation_id,
            causation_id=causation_id,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            owner_id=owner_id,
            occurred_at=occurred_at,
            scenario_id=UUID(as_str(payload["scenario_id"], "scenario_id")),
            server_id=UUID(as_str(payload["server_id"], "server_id")),
            reason=as_str(payload.get("reason", ""), "reason"),
        )
    if event_type == "UserProfileUpdated":
        return UserProfileUpdated(
            event_id=event_id,
            correlation_id=correlation_id,
            causation_id=causation_id,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            owner_id=owner_id,
            occurred_at=occurred_at,
            user_id=UUID(as_str(payload["user_id"], "user_id")),
        )
    raise ValidationError(f"Unknown event_type in stream: {event_type}")


class StreamEventConsumer:
    """Idempotent Redis Streams consumer with atomic deduplication, retries, XAUTOCLAIM, and DLQ."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        publisher: RedisStreamEventPublisher,
        worker_bus: MessageBus,
        consumer_group: str,
        consumer_name: str,
        max_retries: int = 3,
    ) -> None:
        self._session_factory = session_factory
        self._publisher = publisher
        self._worker_bus = worker_bus
        self._consumer_group = consumer_group
        self._consumer_name = consumer_name
        self._max_retries = max_retries
        self._is_group_initialized = False
        self._tick_counter = 0

    async def ensure_ready(self) -> None:
        if not self._is_group_initialized:
            await self._publisher.ensure_consumer_group(self._consumer_group)
            self._is_group_initialized = True

    async def process_message(self, msg: StreamMessage) -> bool:
        """Process one stream message with PostgreSQL atomic deduplication and DLQ isolation."""
        logger = get_logger()
        try:
            event = deserialize_stream_event(msg.fields)
        except Exception as exc:  # DLQ boundary for malformed stream messages
            logger.exception("stream_event_deserialization_failed", extra={"message_id": msg.message_id})
            await self._publisher.send_to_dlq(msg.message_id, msg.fields, str(exc), attempts=1)
            await self._publisher.ack(self._consumer_group, msg.message_id)
            return False

        last_error: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            async with self._session_factory() as claim_session:
                claim_stmt = (
                    pg_insert(processed_events_table)
                    .values(
                        event_id=event.event_id,
                        consumer_group=self._consumer_group,
                        processed_at=datetime.now(UTC),
                    )
                    .on_conflict_do_nothing(index_elements=["event_id", "consumer_group"])
                    .returning(processed_events_table.c.event_id)
                )
                claimed = (await claim_session.execute(claim_stmt)).first()
                if claimed is None:
                    await claim_session.rollback()
                    await self._publisher.ack(self._consumer_group, msg.message_id)
                    logger.info(
                        "duplicate_event_skipped",
                        extra={"event_id": str(event.event_id), "event_type": event.event_type},
                    )
                    return False
                try:
                    await self._worker_bus.handle_event(event)
                    await claim_session.commit()
                    await self._publisher.ack(self._consumer_group, msg.message_id)
                    return True
                except Exception as exc:  # DLQ isolation boundary in worker
                    await claim_session.rollback()
                    last_error = exc
                    logger.exception(
                        "worker_event_handler_failed",
                        extra={
                            "event_id": str(event.event_id),
                            "event_type": event.event_type,
                            "attempt": attempt,
                        },
                    )

        error_text = str(last_error) if last_error is not None else "Unknown worker failure"
        await self._publisher.send_to_dlq(msg.message_id, msg.fields, error_text, attempts=self._max_retries)
        await self._mark_run_failed_if_applicable(event, error_text)
        await self._publisher.ack(self._consumer_group, msg.message_id)
        return False

    async def _mark_run_failed_if_applicable(self, event: DomainEvent, error_text: str) -> None:
        run_id: UUID | None = None
        if isinstance(event, (OptimizationCompleted, ScenarioInfeasibleDetected)):
            run_id = event.run_id
        if run_id is None:
            return
        async with SqlAlchemyUnitOfWork(self._session_factory) as uow:
            await uow.mark_analytics_failed(run_id, error_text[:500])
            await uow.commit()
        if event.owner_id is not None:
            await self._publisher.notify_sse(
                event.owner_id,
                {
                    "event": "analytics_failed",
                    "run_id": str(run_id),
                    "error": error_text[:200],
                    "correlation_id": str(event.correlation_id),
                    "status": "failed",
                },
            )

    async def run_once(self, block_ms: int = 100) -> int:
        """Read and process one batch (plus periodic XAUTOCLAIM recovery) cleanly."""
        await self.ensure_ready()
        processed = 0
        if self._tick_counter % AUTOCLAIM_INTERVAL_TICKS == 0:
            reclaimed = await self._publisher.autoclaim_pending(
                group_name=self._consumer_group,
                consumer_name=self._consumer_name,
                min_idle_ms=AUTOCLAIM_MIN_IDLE_MS,
            )
            for msg in reclaimed:
                await self.process_message(msg)
                processed += 1
        self._tick_counter += 1

        messages = await self._publisher.read_group(
            group_name=self._consumer_group,
            consumer_name=self._consumer_name,
            count=10,
            block_ms=block_ms,
        )
        for msg in messages:
            await self.process_message(msg)
            processed += 1
        return processed

    async def run_forever(
        self,
        stop_event: asyncio.Event,
        on_heartbeat: Callable[[], None] | None = None,
    ) -> None:
        """Continuously consume events until stop_event is set."""
        await self.ensure_ready()
        while not stop_event.is_set():
            if on_heartbeat is not None:
                on_heartbeat()
            await self.run_once(block_ms=500)


def touch_heartbeat(path_str: str) -> None:
    """Update heartbeat file mtime for Docker container healthcheck."""
    hb = Path(path_str)
    hb.parent.mkdir(parents=True, exist_ok=True)
    hb.write_text(datetime.now(UTC).isoformat(), encoding="utf-8")


async def run_worker_service(settings: Settings) -> None:
    """Run OutboxRelay and StreamEventConsumer concurrently under asyncio.TaskGroup."""
    logger = configure_logging("cloud_dss_worker")
    container = create_container(settings)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _request_stop() -> None:
        logger.info("worker_shutdown_signal_received")
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, _request_stop)

    relay = OutboxRelay(
        session_factory=container.session_factory,
        publisher=container.event_publisher,
        batch_size=settings.outbox_batch_size,
        poll_interval_seconds=settings.outbox_poll_interval_seconds,
    )
    consumer = StreamEventConsumer(
        session_factory=container.session_factory,
        publisher=container.event_publisher,
        worker_bus=container.worker_bus,
        consumer_group=settings.worker_consumer_group,
        consumer_name=settings.worker_consumer_name,
        max_retries=settings.worker_max_retries,
    )

    def _heartbeat() -> None:
        touch_heartbeat(settings.worker_heartbeat_path)

    _heartbeat()
    logger.info("worker_service_started", extra={"consumer_group": settings.worker_consumer_group})
    try:
        async with asyncio.TaskGroup() as tg:
            tg.create_task(relay.run_forever(stop_event, on_heartbeat=_heartbeat))
            tg.create_task(consumer.run_forever(stop_event, on_heartbeat=_heartbeat))
    finally:
        await container.close()
        logger.info("worker_service_stopped")


if __name__ == "__main__":
    asyncio.run(run_worker_service(Settings()))
