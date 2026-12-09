"""Integration tests for Extended GP Romero frontier, LP gap, benchmark and sensitivity."""

from __future__ import annotations

from uuid import uuid4

import pytest

from cloud_dss.adapters.solvers.analytics import SolverAnalyticsService
from cloud_dss.adapters.solvers.pyomo_chebyshev import PyomoChebyshevSolver
from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import OptimizationStatus
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.ports import OptimizationProblem
from cloud_dss.domain.value_objects import CRITERION_DIRECTIONS
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings


def _build_problem() -> OptimizationProblem:
    catalog = (
        ServerConfiguration(
            id=uuid4(),
            provider="Yandex Cloud",
            name="yc-bal-8-32",
            region="ru-central1",
            is_fz152_compliant=True,
            specs=CriteriaVector(26_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 9),
        ),
        ServerConfiguration(
            id=uuid4(),
            provider="Selectel",
            name="sel-mem-16-128",
            region="ru-1",
            is_fz152_compliant=True,
            specs=CriteriaVector(64_000.0, 16, 128, 1200, 99.95, 14.0, 20.0, 8),
        ),
        ServerConfiguration(
            id=uuid4(),
            provider="VK Cloud",
            name="vk-cpu-16-32",
            region="ru-msk",
            is_fz152_compliant=True,
            specs=CriteriaVector(38_000.0, 16, 32, 600, 99.90, 16.0, 15.0, 8),
        ),
        ServerConfiguration(
            id=uuid4(),
            provider="Timeweb",
            name="tw-eco-4-16",
            region="ru-spb",
            is_fz152_compliant=True,
            specs=CriteriaVector(12_000.0, 4, 16, 250, 99.90, 20.0, 5.0, 7),
        ),
    )
    targets = {
        CriterionKey.MONTHLY_COST_RUB: 85_000.0,
        CriterionKey.VCPU: 32.0,
        CriterionKey.RAM_GB: 128.0,
        CriterionKey.NVME_GB: 1800.0,
        CriterionKey.ANNUAL_DOWNTIME_MIN: 262.8,
        CriterionKey.LATENCY_MS: 12.0,
        CriterionKey.NETWORK_GBPS: 30.0,
        CriterionKey.SECURITY_SCORE: 9.0,
    }
    goals = tuple(
        GoalSpec(
            criterion=key,
            target_value=targets[key],
            weight=1.0,
            direction=CRITERION_DIRECTIONS[key],
        )
        for key in CriterionKey
    )
    return OptimizationProblem(
        goals=goals,
        hard_constraints=HardConstraints(
            max_monthly_cost_rub=150_000.0,
            min_vcpu=16,
            min_ram_gb=64,
            min_nodes=2,
            max_nodes=5,
            is_ha_required=True,
        ),
        settings=OptimizationSettings(
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=NormalizationMethod.PAYOFF_TABLE,
            alpha=0.0,
            is_pareto_restoration_enabled=True,
        ),
        catalog=catalog,
    )


@pytest.mark.integration
def test_extended_gp_romero_curve_is_monotonic_and_lp_relaxation_bounds_milp() -> None:
    solver = PyomoChebyshevSolver()
    problem = _build_problem()
    payoff = solver.compute_payoff_table(problem)
    alphas = (0.0, 0.25, 0.5, 0.75, 1.0)
    lambdas: list[float] = []
    avg_zs: list[float] = []

    for alpha in alphas:
        sub_problem = OptimizationProblem(
            goals=problem.goals,
            hard_constraints=problem.hard_constraints,
            settings=OptimizationSettings(
                mode=problem.settings.mode,
                normalization=problem.settings.normalization,
                alpha=alpha,
                is_pareto_restoration_enabled=(alpha == 0.0),
            ),
            catalog=problem.catalog,
            payoff_table=payoff,
        )
        outcome = solver.solve(sub_problem)
        assert outcome.status == OptimizationStatus.OPTIMAL
        assert outcome.lambda_value is not None
        assert outcome.weighted_sum_avg is not None
        assert outcome.lp_relaxation_lambda is not None
        assert outcome.integrality_gap is not None
        assert outcome.lp_relaxation_lambda <= outcome.lambda_value + 1e-6
        assert outcome.integrality_gap >= 0.0
        lambdas.append(outcome.lambda_value)
        avg_zs.append(outcome.weighted_sum_avg)

    for idx in range(len(alphas) - 1):
        assert lambdas[idx] <= lambdas[idx + 1] + 1e-6
        assert avg_zs[idx] >= avg_zs[idx + 1] - 1e-6


@pytest.mark.integration
def test_analytics_service_builds_romero_frontier_sensitivity_and_benchmark() -> None:
    solver = PyomoChebyshevSolver()
    problem = _build_problem()
    base_outcome = solver.solve(problem)
    assert base_outcome.status == OptimizationStatus.OPTIMAL

    enriched_problem = OptimizationProblem(
        goals=problem.goals,
        hard_constraints=problem.hard_constraints,
        settings=problem.settings,
        catalog=problem.catalog,
        payoff_table=base_outcome.payoff_table,
    )
    service = SolverAnalyticsService(solver)
    analytics = service.compute_full_analytics(
        problem=enriched_problem,
        base_selected_nodes=base_outcome.selected_nodes,
    )

    assert len(analytics.romero_frontier) == 11
    assert analytics.romero_frontier[0].alpha == pytest.approx(0.0)
    assert analytics.romero_frontier[-1].alpha == pytest.approx(1.0)
    assert len(analytics.weight_sensitivity) == 16
    assert 0.0 <= analytics.stability_index <= 1.0
    assert len(analytics.method_benchmark) == 3
    assert analytics.method_benchmark[0].alpha == pytest.approx(0.0)
    assert analytics.method_benchmark[1].alpha == pytest.approx(0.5)
    assert analytics.method_benchmark[2].alpha == pytest.approx(1.0)
