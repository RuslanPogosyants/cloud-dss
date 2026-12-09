"""Integration tests for Cluster MILP synthesis and Discrete Selection ranking."""

from __future__ import annotations

from uuid import uuid4

import pytest

from cloud_dss.adapters.solvers.pyomo_chebyshev import PyomoChebyshevSolver
from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import OptimizationStatus
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.ports import OptimizationProblem
from cloud_dss.domain.services.normalization import compute_normalization_denominators
from cloud_dss.domain.services.verifier import verify_solution
from cloud_dss.domain.value_objects import CRITERION_DIRECTIONS
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings


def _sample_catalog() -> tuple[ServerConfiguration, ...]:
    return (
        ServerConfiguration(
            id=uuid4(),
            provider="Yandex Cloud",
            name="yc-std-8-32",
            region="ru-central1",
            is_fz152_compliant=True,
            specs=CriteriaVector(28_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 9),
        ),
        ServerConfiguration(
            id=uuid4(),
            provider="Selectel",
            name="sel-comp-16-64",
            region="ru-1",
            is_fz152_compliant=True,
            specs=CriteriaVector(52_000.0, 16, 64, 1000, 99.95, 12.0, 20.0, 9),
        ),
        ServerConfiguration(
            id=uuid4(),
            provider="VK Cloud",
            name="vk-eco-4-16",
            region="ru-msk",
            is_fz152_compliant=True,
            specs=CriteriaVector(14_000.0, 4, 16, 250, 99.90, 18.0, 5.0, 7),
        ),
        ServerConfiguration(
            id=uuid4(),
            provider="AWS EU",
            name="aws-eu-16-64",
            region="eu-central-1",
            is_fz152_compliant=False,
            specs=CriteriaVector(48_000.0, 16, 64, 1000, 99.99, 45.0, 25.0, 8),
        ),
    )


def _sample_goals() -> tuple[GoalSpec, ...]:
    targets = {
        CriterionKey.MONTHLY_COST_RUB: 90_000.0,
        CriterionKey.VCPU: 24.0,
        CriterionKey.RAM_GB: 96.0,
        CriterionKey.NVME_GB: 1500.0,
        CriterionKey.ANNUAL_DOWNTIME_MIN: 262.8,
        CriterionKey.LATENCY_MS: 12.0,
        CriterionKey.NETWORK_GBPS: 25.0,
        CriterionKey.SECURITY_SCORE: 9.0,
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
def test_cluster_synthesis_satisfies_ha_fz152_providers_and_passes_verifier() -> None:
    solver = PyomoChebyshevSolver()
    catalog = _sample_catalog()
    problem = OptimizationProblem(
        goals=_sample_goals(),
        hard_constraints=HardConstraints(
            max_monthly_cost_rub=140_000.0,
            min_vcpu=16,
            min_ram_gb=64,
            min_security_score=8,
            is_fz152_required=True,
            min_nodes=2,
            max_nodes=5,
            is_ha_required=True,
            min_distinct_providers=2,
        ),
        settings=OptimizationSettings(
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=NormalizationMethod.PAYOFF_TABLE,
            alpha=0.0,
            is_pareto_restoration_enabled=True,
        ),
        catalog=catalog,
    )

    outcome = solver.solve(problem)

    assert outcome.status == OptimizationStatus.OPTIMAL
    assert outcome.payoff_table is not None
    total_nodes = sum(n.count for n in outcome.selected_nodes)
    assert 2 <= total_nodes <= 5
    assert len({n.provider for n in outcome.selected_nodes}) >= 2
    assert all(n.provider != "AWS EU" for n in outcome.selected_nodes)

    denoms, _ = compute_normalization_denominators(
        goals=problem.goals,
        settings=problem.settings,
        constraints=problem.hard_constraints,
        catalog_vectors=[s.specs for s in catalog],
        payoff_table=outcome.payoff_table,
    )
    verification = verify_solution(outcome=outcome, problem=problem, denominators=denoms)
    assert verification.is_valid is True, f"Violations: {verification.violations}"


@pytest.mark.integration
def test_discrete_selection_returns_complete_sorted_ranking_of_feasible_servers() -> None:
    solver = PyomoChebyshevSolver()
    catalog = _sample_catalog()
    problem = OptimizationProblem(
        goals=_sample_goals(),
        hard_constraints=HardConstraints(
            is_fz152_required=True,
            min_nodes=1,
            max_nodes=1,
            is_ha_required=False,
        ),
        settings=OptimizationSettings(
            mode=OptimizationMode.DISCRETE_SELECTION,
            normalization=NormalizationMethod.PERCENTAGE_TARGET,
            alpha=0.0,
        ),
        catalog=catalog,
    )

    outcome = solver.solve(problem)

    assert outcome.status == OptimizationStatus.OPTIMAL
    assert len(outcome.selected_nodes) == 1
    assert outcome.selected_nodes[0].count == 1
    assert len(outcome.ranking) == 3  # AWS EU excluded by FZ-152
    lambdas = [item.lambda_value for item in outcome.ranking]
    assert lambdas == sorted(lambdas)
    assert outcome.ranking[0].server_id == outcome.selected_nodes[0].server_id
