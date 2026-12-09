"""Integration tests for cross-aggregate stale invalidation and cache flush."""

from __future__ import annotations

from uuid import uuid4

import pytest
import redis.asyncio as aioredis
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.asyncio import async_sessionmaker

from cloud_dss.adapters.redis_cache import RedisCache
from cloud_dss.adapters.redis_streams import RedisStreamEventPublisher
from cloud_dss.adapters.security import Argon2PasswordHasher
from cloud_dss.adapters.solvers.pyomo_chebyshev import PyomoChebyshevSolver
from cloud_dss.domain.commands import ArchiveServerCommand
from cloud_dss.domain.commands import CreateScenarioCommand
from cloud_dss.domain.commands import RegisterUserCommand
from cloud_dss.domain.commands import RunOptimizationCommand
from cloud_dss.domain.commands import UpdateScenarioCommand
from cloud_dss.domain.commands import UpdateServerCommand
from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import UserRole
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
from cloud_dss.service_layer.sqlalchemy_uow import SqlAlchemyUnitOfWork


def _goals() -> tuple[GoalSpec, ...]:
    targets = {
        CriterionKey.MONTHLY_COST_RUB: 30_000.0,
        CriterionKey.VCPU: 8.0,
        CriterionKey.RAM_GB: 32.0,
        CriterionKey.NVME_GB: 500.0,
        CriterionKey.ANNUAL_DOWNTIME_MIN: 262.8,
        CriterionKey.LATENCY_MS: 12.0,
        CriterionKey.NETWORK_GBPS: 10.0,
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


@pytest.mark.integration
async def test_catalog_update_and_archive_invalidate_only_scenarios_whose_latest_run_used_old_version(
    pg_engine: AsyncEngine,
    redis_client: aioredis.Redis,
) -> None:
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(pg_engine, expire_on_commit=False)
    srv_a = ServerConfiguration(
        id=uuid4(),
        provider="ProviderA",
        name="srv-a",
        region="ru-1",
        is_fz152_compliant=True,
        specs=CriteriaVector(20_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 9),
    )
    srv_b = ServerConfiguration(
        id=uuid4(),
        provider="ProviderB",
        name="srv-b",
        region="ru-2",
        is_fz152_compliant=True,
        specs=CriteriaVector(22_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 9),
    )
    async with SqlAlchemyUnitOfWork(factory) as uow:
        await uow.servers.add(srv_a)
        await uow.servers.add(srv_b)
        await uow.commit()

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
        consumer_group="inval_group",
        consumer_name="worker-1",
    )

    user_id = await api_bus.handle_command(
        RegisterUserCommand(email="stale@test.local", plain_password="Password123!", full_name="Stale Analyst")
    )
    assert isinstance(user_id, type(uuid4()))

    # Scenario 1 uses ProviderA (srv_a)
    sc1_id = await api_bus.handle_command(
        CreateScenarioCommand(
            owner_id=user_id,
            title="Uses A",
            description="",
            goals=_goals(),
            hard_constraints=HardConstraints(
                allowed_providers=("ProviderA",),
                min_nodes=1,
                max_nodes=1,
                is_ha_required=False,
            ),
            settings=OptimizationSettings(
                mode=OptimizationMode.DISCRETE_SELECTION,
                normalization=NormalizationMethod.PAYOFF_TABLE,
            ),
        )
    )
    # Scenario 2 initially uses ProviderA, then switches to ProviderB so its LATEST run uses B!
    sc2_id = await api_bus.handle_command(
        CreateScenarioCommand(
            owner_id=user_id,
            title="Switched to B",
            description="",
            goals=_goals(),
            hard_constraints=HardConstraints(
                allowed_providers=("ProviderA",),
                min_nodes=1,
                max_nodes=1,
                is_ha_required=False,
            ),
            settings=OptimizationSettings(
                mode=OptimizationMode.DISCRETE_SELECTION,
                normalization=NormalizationMethod.PAYOFF_TABLE,
            ),
        )
    )
    assert isinstance(sc1_id, type(uuid4()))
    assert isinstance(sc2_id, type(uuid4()))

    await api_bus.handle_command(
        RunOptimizationCommand(scenario_id=sc1_id, actor_id=user_id, actor_role=UserRole.ANALYST)
    )
    await api_bus.handle_command(
        RunOptimizationCommand(scenario_id=sc2_id, actor_id=user_id, actor_role=UserRole.ANALYST)
    )

    # Switch Scenario 2 to ProviderB and re-run so latest_run_id uses srv_b (previous run used srv_a)
    await api_bus.handle_command(
        UpdateScenarioCommand(
            scenario_id=sc2_id,
            actor_id=user_id,
            actor_role=UserRole.ANALYST,
            title="Switched to B",
            description="",
            goals=_goals(),
            hard_constraints=HardConstraints(
                allowed_providers=("ProviderB",),
                min_nodes=1,
                max_nodes=1,
                is_ha_required=False,
            ),
            settings=OptimizationSettings(
                mode=OptimizationMode.DISCRETE_SELECTION,
                normalization=NormalizationMethod.PAYOFF_TABLE,
            ),
        )
    )
    await api_bus.handle_command(
        RunOptimizationCommand(scenario_id=sc2_id, actor_id=user_id, actor_role=UserRole.ANALYST)
    )
    await relay.run_once()
    await consumer.run_once(block_ms=10)

    # Seed cache keys to verify worker clears payoff:* and catalog:*
    await cache.set_json("payoff:old", {"a": 1}, 300)
    await cache.set_json("catalog:old", {"a": 1}, 300)

    # Update srv_a price by +40% (v1 -> v2)
    await api_bus.handle_command(
        UpdateServerCommand(
            server_id=srv_a.id,
            provider=srv_a.provider,
            name=srv_a.name,
            region=srv_a.region,
            is_fz152_compliant=srv_a.is_fz152_compliant,
            specs=CriteriaVector(28_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 9),
        )
    )
    await relay.run_once()
    await consumer.run_once(block_ms=10)

    assert await cache.get_json("payoff:old") is None
    assert await cache.get_json("catalog:old") is None

    async with SqlAlchemyUnitOfWork(factory) as uow:
        sc1 = await uow.scenarios.get(sc1_id)
        sc2 = await uow.scenarios.get(sc2_id)
    assert sc1 is not None and sc1.is_stale is True
    assert sc2 is not None and sc2.is_stale is False  # used srv_a only in older run!

    # Now archive srv_b -> sc2 must become stale!
    await api_bus.handle_command(ArchiveServerCommand(server_id=srv_b.id))
    await relay.run_once()
    await consumer.run_once(block_ms=10)

    async with SqlAlchemyUnitOfWork(factory) as uow:
        sc2_after = await uow.scenarios.get(sc2_id)
    assert sc2_after is not None and sc2_after.is_stale is True
    assert sc2_after.stale_reason is not None
