"""Integration tests for versioned Redis Payoff cache and SCAN prefix deletion."""

from __future__ import annotations

from uuid import uuid4

import pytest
import redis.asyncio as aioredis

from cloud_dss.adapters.redis_cache import RedisCache
from cloud_dss.domain.commands import CreateScenarioCommand
from cloud_dss.domain.commands import RunOptimizationCommand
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
from cloud_dss.service_layer.handlers import ServiceDependencies
from cloud_dss.service_layer.handlers import build_api_message_bus
from tests.unit.service_layer.fakes import FakeOptimizationEngine
from tests.unit.service_layer.fakes import FakePasswordHasher
from tests.unit.service_layer.fakes import FakeUnitOfWork


def _goals() -> tuple[GoalSpec, ...]:
    targets = {
        CriterionKey.MONTHLY_COST_RUB: 80_000.0,
        CriterionKey.VCPU: 16.0,
        CriterionKey.RAM_GB: 64.0,
        CriterionKey.NVME_GB: 1000.0,
        CriterionKey.ANNUAL_DOWNTIME_MIN: 262.8,
        CriterionKey.LATENCY_MS: 15.0,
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
async def test_redis_payoff_cache_hits_on_unchanged_catalog_and_misses_immediately_after_server_update(
    redis_client: aioredis.Redis,
) -> None:
    cache = RedisCache(redis_client)
    uow = FakeUnitOfWork()
    srv = ServerConfiguration(
        id=uuid4(),
        provider="Selectel",
        name="sel-8-32",
        region="ru-msk",
        is_fz152_compliant=True,
        specs=CriteriaVector(25_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 9),
    )
    uow._servers_store[srv.id] = srv
    engine = FakeOptimizationEngine()
    deps = ServiceDependencies(
        uow_factory=lambda: uow,
        engine=engine,
        cache=cache,
        password_hasher=FakePasswordHasher(),
    )
    bus = build_api_message_bus(deps)
    owner_id = uuid4()

    scenario_id = await bus.handle_command(
        CreateScenarioCommand(
            owner_id=owner_id,
            title="Cache Test",
            description="",
            goals=_goals(),
            hard_constraints=HardConstraints(min_nodes=2, max_nodes=5, is_ha_required=True),
            settings=OptimizationSettings(
                mode=OptimizationMode.CLUSTER_SYNTHESIS,
                normalization=NormalizationMethod.PAYOFF_TABLE,
            ),
        )
    )
    assert isinstance(scenario_id, type(owner_id))

    # Run 1 -> cache miss -> computes PayoffTable (call #1)
    await bus.handle_command(
        RunOptimizationCommand(scenario_id=scenario_id, actor_id=owner_id, actor_role=UserRole.ANALYST)
    )
    assert len(engine.payoff_calls) == 1

    # Run 2 -> unchanged catalog_fingerprint -> cache hit! No extra payoff computation
    await bus.handle_command(
        RunOptimizationCommand(scenario_id=scenario_id, actor_id=owner_id, actor_role=UserRole.ANALYST)
    )
    assert len(engine.payoff_calls) == 1
    stats_after_hit = await cache.get_stats()
    assert stats_after_hit.hits == 1
    assert stats_after_hit.misses == 1

    # Server updated (version 1 -> 2) -> catalog_fingerprint changes immediately -> ZERO stale-read window!
    await bus.handle_command(
        UpdateServerCommand(
            server_id=srv.id,
            provider=srv.provider,
            name=srv.name,
            region=srv.region,
            is_fz152_compliant=srv.is_fz152_compliant,
            specs=CriteriaVector(35_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 9),
        )
    )
    await bus.handle_command(
        RunOptimizationCommand(scenario_id=scenario_id, actor_id=owner_id, actor_role=UserRole.ANALYST)
    )
    assert len(engine.payoff_calls) == 2

    deleted = await cache.delete_by_prefix("payoff:")
    assert deleted == 2
