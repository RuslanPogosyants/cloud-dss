"""Unit tests for domain aggregates and lifecycle events."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from uuid import uuid4

import pytest

from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import OptimizationStatus
from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.events import OptimizationCompleted
from cloud_dss.domain.events import ParetoDominanceRestored
from cloud_dss.domain.events import ScenarioConfigurationUpdated
from cloud_dss.domain.events import ScenarioInfeasibleDetected
from cloud_dss.domain.events import ScenarioInvalidatedByCatalogChange
from cloud_dss.domain.events import ServerConfigurationArchived
from cloud_dss.domain.events import ServerConfigurationChanged
from cloud_dss.domain.events import UserProfileUpdated
from cloud_dss.domain.exceptions import InvariantViolationError
from cloud_dss.domain.model import DecisionScenario
from cloud_dss.domain.model import OptimizationRun
from cloud_dss.domain.model import ScenarioConfigUpdate
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.model import ServerSpecUpdate
from cloud_dss.domain.model import User
from cloud_dss.domain.model import UserProfileUpdate
from cloud_dss.domain.value_objects import CRITERION_DIRECTIONS
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings
from cloud_dss.domain.value_objects import ParetoDelta


def _default_goals() -> tuple[GoalSpec, ...]:
    targets: dict[CriterionKey, float] = {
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


def _sample_specs(cost: float = 30_000.0) -> CriteriaVector:
    return CriteriaVector(
        monthly_cost_rub=cost,
        vcpu=8,
        ram_gb=32,
        nvme_gb=500,
        sla_percent=99.95,
        latency_ms=10.0,
        network_gbps=10.0,
        security_score=8,
    )


def test_decision_scenario_rejects_incomplete_goals_when_fewer_than_eight() -> None:
    with pytest.raises(InvariantViolationError, match="8"):
        DecisionScenario(
            id=uuid4(),
            owner_id=uuid4(),
            title="Incomplete",
            description="",
            goals=_default_goals()[:7],
            hard_constraints=HardConstraints(),
            settings=OptimizationSettings(),
        )


def test_decision_scenario_rejects_ha_or_multi_node_when_discrete_selection_mode() -> None:
    with pytest.raises(InvariantViolationError):
        DecisionScenario(
            id=uuid4(),
            owner_id=uuid4(),
            title="Bad Discrete",
            description="",
            goals=_default_goals(),
            hard_constraints=HardConstraints(min_nodes=2, max_nodes=4, is_ha_required=True),
            settings=OptimizationSettings(mode=OptimizationMode.DISCRETE_SELECTION),
        )


def test_decision_scenario_emits_stale_and_clears_on_optimization_run() -> None:
    corr_id = uuid4()
    scenario = DecisionScenario(
        id=uuid4(),
        owner_id=uuid4(),
        title="Fintech",
        description="Initial",
        goals=_default_goals(),
        hard_constraints=HardConstraints(min_nodes=2, max_nodes=6, is_ha_required=True),
        settings=OptimizationSettings(),
    )

    scenario.update_configuration(
        ScenarioConfigUpdate(
            title="Fintech v2",
            description="Updated",
            goals=_default_goals(),
            hard_constraints=HardConstraints(min_nodes=2, max_nodes=8, is_ha_required=True),
            settings=OptimizationSettings(),
        ),
        correlation_id=corr_id,
    )

    assert scenario.is_stale is True
    assert scenario.version_number == 2
    events = scenario.collect_new_events()
    assert len(events) == 1
    assert isinstance(events[0], ScenarioConfigurationUpdated)

    pareto_delta = ParetoDelta(
        phase1_lambda=0.3,
        phase2_lambda=0.3,
        phase1_weighted_sum=0.5,
        phase2_weighted_sum=0.3,
        improved_criteria={CriterionKey.MONTHLY_COST_RUB: (100.0, 80.0)},
    )
    run = OptimizationRun(
        id=uuid4(),
        scenario_id=scenario.id,
        owner_id=scenario.owner_id,
        status=OptimizationStatus.OPTIMAL,
        mode=OptimizationMode.CLUSTER_SYNTHESIS,
        normalization=NormalizationMethod.PAYOFF_TABLE,
        alpha=0.0,
        lambda_value=0.3,
        lp_relaxation_lambda=0.25,
        integrality_gap=0.1667,
        is_pareto_restored=True,
        pareto_delta=pareto_delta,
        input_snapshot={},
        selected_nodes=(),
        achieved_criteria={},
        deviations=(),
        ranking=(),
        payoff_table=None,
        warnings=(),
        solve_time_ms=12.5,
        correlation_id=corr_id,
        created_at=datetime.now(UTC),
    )

    scenario.record_optimization_run(run, correlation_id=corr_id)

    assert scenario.is_stale is False
    assert scenario.latest_run_id == run.id
    run_events = scenario.collect_new_events()
    assert [type(e) for e in run_events] == [OptimizationCompleted, ParetoDominanceRestored]


def test_decision_scenario_emits_infeasible_and_catalog_invalidation_events() -> None:
    corr_id = uuid4()
    scenario = DecisionScenario(
        id=uuid4(),
        owner_id=uuid4(),
        title="Tight",
        description="",
        goals=_default_goals(),
        hard_constraints=HardConstraints(),
        settings=OptimizationSettings(),
    )
    infeasible_run = OptimizationRun(
        id=uuid4(),
        scenario_id=scenario.id,
        owner_id=scenario.owner_id,
        status=OptimizationStatus.INFEASIBLE,
        mode=OptimizationMode.CLUSTER_SYNTHESIS,
        normalization=NormalizationMethod.PAYOFF_TABLE,
        alpha=0.0,
        lambda_value=None,
        lp_relaxation_lambda=None,
        integrality_gap=None,
        is_pareto_restored=False,
        pareto_delta=None,
        input_snapshot={},
        selected_nodes=(),
        achieved_criteria={},
        deviations=(),
        ranking=(),
        payoff_table=None,
        warnings=(),
        solve_time_ms=5.0,
        correlation_id=corr_id,
        created_at=datetime.now(UTC),
    )

    scenario.record_optimization_run(infeasible_run, correlation_id=corr_id)
    assert [type(e) for e in scenario.collect_new_events()] == [ScenarioInfeasibleDetected]

    server_id = uuid4()
    scenario.mark_stale_from_catalog(server_id=server_id, reason="Цена изменена", correlation_id=corr_id)
    assert scenario.is_stale is True
    assert scenario.stale_reason == "Цена изменена"
    inval_events = scenario.collect_new_events()
    assert len(inval_events) == 1
    assert isinstance(inval_events[0], ScenarioInvalidatedByCatalogChange)
    assert inval_events[0].server_id == server_id


def test_server_configuration_increments_version_on_update_and_archive() -> None:
    corr_id = uuid4()
    server = ServerConfiguration(
        id=uuid4(),
        provider="Yandex Cloud",
        name="yc-c8-m32",
        region="ru-central1",
        is_fz152_compliant=True,
        specs=_sample_specs(30_000.0),
    )

    server.update_specs(
        ServerSpecUpdate(
            provider="Yandex Cloud",
            name="yc-c8-m32",
            region="ru-central1",
            is_fz152_compliant=True,
            specs=_sample_specs(42_000.0),
        ),
        correlation_id=corr_id,
    )
    assert server.version_number == 2
    ev1 = server.collect_new_events()
    assert len(ev1) == 1
    assert isinstance(ev1[0], ServerConfigurationChanged)
    assert ev1[0].new_version_number == 2

    server.archive(correlation_id=corr_id)
    assert server.is_active is False
    assert server.version_number == 3
    ev2 = server.collect_new_events()
    assert len(ev2) == 1
    assert isinstance(ev2[0], ServerConfigurationArchived)
    assert ev2[0].new_version_number == 3


def test_user_update_profile_emits_event_without_password_hash() -> None:
    user = User(
        id=uuid4(),
        email="analyst@cloud-dss.local",
        password_hash="argon2id$secret",
        full_name="Аналитик",
        role=UserRole.ANALYST,
    )

    user.update_profile(
        UserProfileUpdate(
            full_name="Старший Аналитик",
            default_normalization=NormalizationMethod.CATALOG_RANGE,
            default_mode=OptimizationMode.DISCRETE_SELECTION,
        ),
        correlation_id=uuid4(),
    )

    events = user.collect_new_events()
    assert len(events) == 1
    assert isinstance(events[0], UserProfileUpdated)
    assert user.default_normalization == NormalizationMethod.CATALOG_RANGE
    assert user.default_mode == OptimizationMode.DISCRETE_SELECTION
