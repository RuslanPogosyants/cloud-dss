"""Unit tests for scenario command handlers, payoff caching, and Outbox drainage."""

from __future__ import annotations

from uuid import uuid4

import pytest

from cloud_dss.domain.commands import CreateScenarioCommand
from cloud_dss.domain.commands import RunOptimizationCommand
from cloud_dss.domain.commands import UpdateScenarioCommand
from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import OptimizationStatus
from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.events import OptimizationCompleted
from cloud_dss.domain.events import ParetoDominanceRestored
from cloud_dss.domain.events import ScenarioConfigurationUpdated
from cloud_dss.domain.events import ScenarioInfeasibleDetected
from cloud_dss.domain.exceptions import AuthorizationError
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.value_objects import CRITERION_DIRECTIONS
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings
from cloud_dss.service_layer.handlers import ServiceDependencies
from cloud_dss.service_layer.handlers import build_api_message_bus
from tests.unit.service_layer.fakes import FakeCache
from tests.unit.service_layer.fakes import FakeOptimizationEngine
from tests.unit.service_layer.fakes import FakePasswordHasher
from tests.unit.service_layer.fakes import FakeUnitOfWork


def _goals() -> tuple[GoalSpec, ...]:
    targets = {
        CriterionKey.MONTHLY_COST_RUB: 100_000.0,
        CriterionKey.VCPU: 16.0,
        CriterionKey.RAM_GB: 64.0,
        CriterionKey.NVME_GB: 1000.0,
        CriterionKey.ANNUAL_DOWNTIME_MIN: 262.8,
        CriterionKey.LATENCY_MS: 20.0,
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


def _seed_server(uow: FakeUnitOfWork) -> ServerConfiguration:
    srv = ServerConfiguration(
        id=uuid4(),
        provider="Yandex Cloud",
        name="yc-std-8-32",
        region="ru-central1",
        is_fz152_compliant=True,
        specs=CriteriaVector(28_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 9),
    )
    uow._servers_store[srv.id] = srv
    return srv


async def test_run_optimization_drains_outbox_events_and_reuses_cached_payoff_table() -> None:
    uow = FakeUnitOfWork()
    _seed_server(uow)
    cache = FakeCache()
    engine = FakeOptimizationEngine(status=OptimizationStatus.OPTIMAL, is_pareto_restored=True)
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
            title="Fintech",
            description="Test",
            goals=_goals(),
            hard_constraints=HardConstraints(min_nodes=2, max_nodes=6, is_ha_required=True),
            settings=OptimizationSettings(
                mode=OptimizationMode.CLUSTER_SYNTHESIS,
                normalization=NormalizationMethod.PAYOFF_TABLE,
            ),
        )
    )
    assert isinstance(scenario_id, type(owner_id))

    # First optimization: cache miss -> compute_payoff_table called once, injected into solve()
    run1_id = await bus.handle_command(
        RunOptimizationCommand(scenario_id=scenario_id, actor_id=owner_id, actor_role=UserRole.ANALYST)
    )
    assert isinstance(run1_id, type(owner_id))
    assert len(engine.payoff_calls) == 1
    assert engine.solve_calls[0].payoff_table is not None
    assert [type(e) for e in uow.outbox_events] == [OptimizationCompleted, ParetoDominanceRestored]
    assert uow.analytics_rows[run1_id]["status"] == "pending"

    # Second optimization with unchanged catalog -> cache hit! compute_payoff_table NOT called again
    await bus.handle_command(
        RunOptimizationCommand(scenario_id=scenario_id, actor_id=owner_id, actor_role=UserRole.ANALYST)
    )
    assert len(engine.payoff_calls) == 1
    assert cache.hits == 1


async def test_update_scenario_marks_stale_and_blocks_non_owner_analyst() -> None:
    uow = FakeUnitOfWork()
    deps = ServiceDependencies(
        uow_factory=lambda: uow,
        engine=FakeOptimizationEngine(),
        cache=FakeCache(),
        password_hasher=FakePasswordHasher(),
    )
    bus = build_api_message_bus(deps)
    owner_id = uuid4()
    intruder_id = uuid4()

    scenario_id = await bus.handle_command(
        CreateScenarioCommand(
            owner_id=owner_id,
            title="Private",
            description="",
            goals=_goals(),
            hard_constraints=HardConstraints(),
            settings=OptimizationSettings(),
        )
    )
    assert isinstance(scenario_id, type(owner_id))

    with pytest.raises(AuthorizationError):
        await bus.handle_command(
            UpdateScenarioCommand(
                scenario_id=scenario_id,
                actor_id=intruder_id,
                actor_role=UserRole.ANALYST,
                title="Hacked",
                description="",
                goals=_goals(),
                hard_constraints=HardConstraints(),
                settings=OptimizationSettings(),
            )
        )

    await bus.handle_command(
        UpdateScenarioCommand(
            scenario_id=scenario_id,
            actor_id=owner_id,
            actor_role=UserRole.ANALYST,
            title="Updated",
            description="New desc",
            goals=_goals(),
            hard_constraints=HardConstraints(),
            settings=OptimizationSettings(),
        )
    )

    saved = uow._scenarios_store[scenario_id]
    assert saved.is_stale is True
    assert [type(e) for e in uow.outbox_events] == [ScenarioConfigurationUpdated]


async def test_infeasible_run_drains_scenario_infeasible_detected_to_outbox() -> None:
    uow = FakeUnitOfWork()
    _seed_server(uow)
    deps = ServiceDependencies(
        uow_factory=lambda: uow,
        engine=FakeOptimizationEngine(status=OptimizationStatus.INFEASIBLE),
        cache=FakeCache(),
        password_hasher=FakePasswordHasher(),
    )
    bus = build_api_message_bus(deps)
    owner_id = uuid4()
    scenario_id = await bus.handle_command(
        CreateScenarioCommand(
            owner_id=owner_id,
            title="Impossible",
            description="",
            goals=_goals(),
            hard_constraints=HardConstraints(),
            settings=OptimizationSettings(normalization=NormalizationMethod.PERCENTAGE_TARGET),
        )
    )
    assert isinstance(scenario_id, type(owner_id))

    await bus.handle_command(
        RunOptimizationCommand(scenario_id=scenario_id, actor_id=owner_id, actor_role=UserRole.ANALYST)
    )

    assert [type(e) for e in uow.outbox_events] == [ScenarioInfeasibleDetected]
