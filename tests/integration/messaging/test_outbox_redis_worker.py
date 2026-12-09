"""Integration tests for full Outbox -> Redis Streams -> Idempotent Worker -> DLQ flow."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
import redis.asyncio as aioredis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.asyncio import async_sessionmaker

from cloud_dss.adapters.orm import processed_events_table
from cloud_dss.adapters.orm import run_analytics_views_table
from cloud_dss.adapters.redis_cache import RedisCache
from cloud_dss.adapters.redis_streams import DLQ_STREAM_KEY
from cloud_dss.adapters.redis_streams import RedisStreamEventPublisher
from cloud_dss.adapters.security import Argon2PasswordHasher
from cloud_dss.adapters.solvers.pyomo_chebyshev import PyomoChebyshevSolver
from cloud_dss.domain.commands import CreateScenarioCommand
from cloud_dss.domain.commands import RegisterUserCommand
from cloud_dss.domain.commands import RunOptimizationCommand
from cloud_dss.domain.commands import UpdateProfileCommand
from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.events import DomainEvent
from cloud_dss.domain.events import OptimizationCompleted
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.value_objects import CRITERION_DIRECTIONS
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings
from cloud_dss.entrypoints.outbox_relay import OutboxRelay
from cloud_dss.entrypoints.worker import StreamEventConsumer
from cloud_dss.service_layer.handlers import ServiceDependencies
from cloud_dss.service_layer.handlers import build_api_message_bus
from cloud_dss.service_layer.handlers import build_worker_message_bus
from cloud_dss.service_layer.message_bus import MessageBus
from cloud_dss.service_layer.sqlalchemy_uow import SqlAlchemyUnitOfWork


def _goals() -> tuple[GoalSpec, ...]:
    targets = {
        CriterionKey.MONTHLY_COST_RUB: 70_000.0,
        CriterionKey.VCPU: 16.0,
        CriterionKey.RAM_GB: 64.0,
        CriterionKey.NVME_GB: 1000.0,
        CriterionKey.ANNUAL_DOWNTIME_MIN: 262.8,
        CriterionKey.LATENCY_MS: 12.0,
        CriterionKey.NETWORK_GBPS: 20.0,
        CriterionKey.SECURITY_SCORE: 8.0,
    }
    return tuple(
        GoalSpec(
            criterion=key,
            target_value=targets[key],
            weight=1.0,
            direction=CRITERION_DIRECTIONS[key],
        )
        for key in CriterionKey
    )


async def _seed_catalog(factory: async_sessionmaker[AsyncSession]) -> None:
    servers = (
        ServerConfiguration(
            id=uuid4(),
            provider="Yandex Cloud",
            name="yc-8-32",
            region="ru-central1",
            is_fz152_compliant=True,
            specs=CriteriaVector(28_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 9),
        ),
        ServerConfiguration(
            id=uuid4(),
            provider="Selectel",
            name="sel-16-64",
            region="ru-msk",
            is_fz152_compliant=True,
            specs=CriteriaVector(52_000.0, 16, 64, 1000, 99.95, 11.0, 20.0, 9),
        ),
    )
    async with SqlAlchemyUnitOfWork(factory) as uow:
        for srv in servers:
            await uow.servers.add(srv)
        await uow.commit()


@pytest.mark.integration
async def test_relay_stream_worker_processes_analytics_and_acks_audit_events_cleanly(
    pg_engine: AsyncEngine,
    redis_client: aioredis.Redis,
) -> None:
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(pg_engine, expire_on_commit=False)
    await _seed_catalog(factory)

    cache = RedisCache(redis_client)
    publisher = RedisStreamEventPublisher(redis_client)
    deps = ServiceDependencies(
        uow_factory=lambda: SqlAlchemyUnitOfWork(factory),
        engine=PyomoChebyshevSolver(),
        cache=cache,
        password_hasher=Argon2PasswordHasher(),
        event_publisher=publisher,
    )
    api_bus = build_api_message_bus(deps)
    worker_bus = build_worker_message_bus(deps)
    relay = OutboxRelay(factory, publisher)
    consumer = StreamEventConsumer(
        session_factory=factory,
        publisher=publisher,
        worker_bus=worker_bus,
        consumer_group="test_group",
        consumer_name="worker-1",
    )

    user_id = await api_bus.handle_command(
        RegisterUserCommand(email="w@test.local", plain_password="Password123!", full_name="Worker User")
    )
    assert isinstance(user_id, type(uuid4()))

    # Audit-only event: UserProfileUpdated
    await api_bus.handle_command(
        UpdateProfileCommand(
            user_id=user_id,
            full_name="Updated User",
            default_normalization=NormalizationMethod.PAYOFF_TABLE,
            default_mode=OptimizationMode.CLUSTER_SYNTHESIS,
        )
    )

    scenario_id = await api_bus.handle_command(
        CreateScenarioCommand(
            owner_id=user_id,
            title="Worker Scenario",
            description="E2E worker test",
            goals=_goals(),
            hard_constraints=HardConstraints(min_nodes=2, max_nodes=4, is_ha_required=True),
            settings=OptimizationSettings(),
        )
    )
    assert isinstance(scenario_id, type(uuid4()))

    run_id = await api_bus.handle_command(
        RunOptimizationCommand(scenario_id=scenario_id, actor_id=user_id, actor_role=UserRole.ANALYST)
    )
    assert isinstance(run_id, type(uuid4()))

    assert await relay.run_once() >= 2
    processed_count = await consumer.run_once(block_ms=10)
    assert processed_count >= 2

    async with pg_engine.connect() as conn:
        analytics = (
            (await conn.execute(select(run_analytics_views_table).where(run_analytics_views_table.c.run_id == run_id)))
            .mappings()
            .first()
        )
        processed_rows = (await conn.execute(select(processed_events_table))).all()

    assert analytics is not None
    assert analytics["status"] == "ready"
    assert len(analytics["romero_frontier_json"]) == 11
    assert len(analytics["method_benchmark_json"]) == 3
    assert len(processed_rows) >= 2
    assert await redis_client.xlen(DLQ_STREAM_KEY) == 0


@pytest.mark.integration
async def test_worker_deduplicates_concurrent_same_event_id_delivery(
    pg_engine: AsyncEngine,
    redis_client: aioredis.Redis,
) -> None:
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(pg_engine, expire_on_commit=False)
    publisher = RedisStreamEventPublisher(redis_client)
    execution_count = 0
    entered_event = asyncio.Event()
    release_event = asyncio.Event()

    async def gated_handler(event: OptimizationCompleted) -> None:
        nonlocal execution_count
        entered_event.set()
        await asyncio.wait_for(release_event.wait(), timeout=2.0)
        execution_count += 1

    worker_bus = MessageBus(command_handlers={}, event_handlers={OptimizationCompleted: [gated_handler]})
    consumer = StreamEventConsumer(
        session_factory=factory,
        publisher=publisher,
        worker_bus=worker_bus,
        consumer_group="dedup_group",
        consumer_name="worker-a",
    )
    await publisher.ensure_consumer_group("dedup_group")

    shared_event_id = uuid4()
    fields = {
        "seq_id": "1",
        "event_id": str(shared_event_id),
        "event_type": "OptimizationCompleted",
        "aggregate_type": "DecisionScenario",
        "aggregate_id": str(uuid4()),
        "owner_id": str(uuid4()),
        "correlation_id": str(uuid4()),
        "causation_id": "",
        "payload_json": f'{{"run_id": "{uuid4()}", "scenario_id": "{uuid4()}", "lambda_value": 0.1}}',
        "occurred_at": "2026-12-02T20:00:00+00:00",
    }
    msg1_id = await redis_client.xadd("dss:events", dict(fields))
    msg2_id = await redis_client.xadd("dss:events", dict(fields))

    messages = await publisher.read_group("dedup_group", "worker-a", count=10, block_ms=10)
    assert len(messages) == 2
    assert {m.message_id for m in messages} == {str(msg1_id), str(msg2_id)}

    task1 = asyncio.create_task(consumer.process_message(messages[0]))
    await asyncio.wait_for(entered_event.wait(), timeout=2.0)
    task2 = asyncio.create_task(consumer.process_message(messages[1]))
    release_event.set()
    await asyncio.wait_for(asyncio.gather(task1, task2), timeout=3.0)

    assert execution_count == 1


@pytest.mark.integration
async def test_worker_routes_persistent_failure_to_dlq_and_marks_analytics_failed(
    pg_engine: AsyncEngine,
    redis_client: aioredis.Redis,
) -> None:
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(pg_engine, expire_on_commit=False)
    await _seed_catalog(factory)
    publisher = RedisStreamEventPublisher(redis_client)
    cache = RedisCache(redis_client)
    deps = ServiceDependencies(
        uow_factory=lambda: SqlAlchemyUnitOfWork(factory),
        engine=PyomoChebyshevSolver(),
        cache=cache,
        password_hasher=Argon2PasswordHasher(),
        event_publisher=publisher,
    )
    api_bus = build_api_message_bus(deps)
    user_id = await api_bus.handle_command(
        RegisterUserCommand(email="dlq@test.local", plain_password="Password123!", full_name="DLQ User")
    )
    assert isinstance(user_id, type(uuid4()))
    scenario_id = await api_bus.handle_command(
        CreateScenarioCommand(
            owner_id=user_id,
            title="DLQ Scenario",
            description="",
            goals=_goals(),
            hard_constraints=HardConstraints(min_nodes=2, max_nodes=4, is_ha_required=True),
            settings=OptimizationSettings(),
        )
    )
    assert isinstance(scenario_id, type(uuid4()))
    run_id = await api_bus.handle_command(
        RunOptimizationCommand(scenario_id=scenario_id, actor_id=user_id, actor_role=UserRole.ANALYST)
    )
    assert isinstance(run_id, type(uuid4()))

    attempts = 0

    async def always_fail(event: DomainEvent) -> None:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("Persistent solver failure")

    failing_bus = MessageBus(command_handlers={}, event_handlers={OptimizationCompleted: [always_fail]})
    relay = OutboxRelay(factory, publisher)
    consumer = StreamEventConsumer(
        session_factory=factory,
        publisher=publisher,
        worker_bus=failing_bus,
        consumer_group="dlq_group",
        consumer_name="worker-dlq",
        max_retries=3,
    )

    await relay.run_once()
    await consumer.run_once(block_ms=10)

    assert attempts == 3
    stats = await publisher.get_stream_stats("dlq_group")
    assert stats.dlq_length == 1
    assert stats.pending_count == 0

    async with pg_engine.connect() as conn:
        row = (
            (await conn.execute(select(run_analytics_views_table).where(run_analytics_views_table.c.run_id == run_id)))
            .mappings()
            .first()
        )
    assert row is not None
    assert row["status"] == "failed"
    assert "Persistent solver failure" in str(row["error_text"])
