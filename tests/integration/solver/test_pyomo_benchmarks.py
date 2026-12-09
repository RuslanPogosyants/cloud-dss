"""Analytical benchmark tests for PyomoChebyshevSolver on real appsi_highs."""

from __future__ import annotations

from uuid import uuid4

import pytest

from cloud_dss.adapters.solvers.pyomo_chebyshev import PyomoChebyshevSolver
from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import GoalDirection
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import OptimizationStatus
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.ports import LinearConstraintSpec
from cloud_dss.domain.ports import LinearGoalSpec
from cloud_dss.domain.ports import LinearGPProblem
from cloud_dss.domain.ports import OptimizationProblem
from cloud_dss.domain.services.normalization import compute_normalization_denominators
from cloud_dss.domain.value_objects import CRITERION_DIRECTIONS
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings


@pytest.mark.integration
def test_benchmark_1_linear_gp_chebyshev_vs_weighted_matches_analytical_optima() -> None:
    solver = PyomoChebyshevSolver()
    base_constraints = (LinearConstraintSpec(coefficients=(1.0, 1.0), rhs=10.0, direction=GoalDirection.LE),)

    # Case 1: w=(0.5, 0.5), alpha=0 -> (2.5, 7.5), lambda=0.1875
    prob_equal = LinearGPProblem(
        variable_count=2,
        goals=(
            LinearGoalSpec((4.0, 2.0), 40.0, GoalDirection.GE, 0.5, 40.0),
            LinearGoalSpec((1.0, 3.0), 40.0, GoalDirection.GE, 0.5, 40.0),
        ),
        constraints=base_constraints,
        alpha=0.0,
    )
    res_equal = solver.solve_linear_gp(prob_equal)
    assert res_equal.status == OptimizationStatus.OPTIMAL
    assert res_equal.variables[0] == pytest.approx(2.5, abs=1e-5)
    assert res_equal.variables[1] == pytest.approx(7.5, abs=1e-5)
    assert res_equal.lambda_value == pytest.approx(0.1875, abs=1e-5)

    # Case 2: w=(0.55, 0.45), alpha=0 -> (3.25, 6.75), lambda=0.185625
    prob_cheb = LinearGPProblem(
        variable_count=2,
        goals=(
            LinearGoalSpec((4.0, 2.0), 40.0, GoalDirection.GE, 0.55, 40.0),
            LinearGoalSpec((1.0, 3.0), 40.0, GoalDirection.GE, 0.45, 40.0),
        ),
        constraints=base_constraints,
        alpha=0.0,
    )
    res_cheb = solver.solve_linear_gp(prob_cheb)
    assert res_cheb.status == OptimizationStatus.OPTIMAL
    assert res_cheb.variables[0] == pytest.approx(3.25, abs=1e-5)
    assert res_cheb.variables[1] == pytest.approx(6.75, abs=1e-5)
    assert res_cheb.lambda_value == pytest.approx(0.185625, abs=1e-5)

    # Case 3: w=(0.55, 0.45), alpha=1 -> corner solution (10, 0), max z_k = 0.3375
    prob_weighted = LinearGPProblem(
        variable_count=2,
        goals=prob_cheb.goals,
        constraints=base_constraints,
        alpha=1.0,
    )
    res_weighted = solver.solve_linear_gp(prob_weighted)
    assert res_weighted.status == OptimizationStatus.OPTIMAL
    assert res_weighted.variables[0] == pytest.approx(10.0, abs=1e-5)
    assert res_weighted.variables[1] == pytest.approx(0.0, abs=1e-5)
    assert res_weighted.lambda_value == pytest.approx(0.3375, abs=1e-5)


def _make_benchmark2_problem() -> tuple[
    OptimizationProblem,
    ServerConfiguration,
    ServerConfiguration,
    ServerConfiguration,
]:
    # Non-active 5 criteria match exact targets with tiny weight so active weights remain ~0.20, 0.60, 0.20
    # Wait: let's keep exact ratio 20:60:20 and negligible 1e-6 weight on the 5 matched criteria
    # so normalized active weights are within 1e-5 of 0.20, 0.60, 0.20!
    cfg_a = ServerConfiguration(
        id=uuid4(),
        provider="CloudA",
        name="Config-A",
        region="ru-1",
        is_fz152_compliant=True,
        specs=CriteriaVector(100.0, 8, 32, 500, 99.95, 50.0, 10.0, 8),
    )
    cfg_b = ServerConfiguration(
        id=uuid4(),
        provider="CloudB",
        name="Config-B",
        region="ru-1",
        is_fz152_compliant=True,
        specs=CriteriaVector(100.0, 8, 32, 500, 99.95, 25.0, 10.0, 8),
    )
    cfg_c = ServerConfiguration(
        id=uuid4(),
        provider="CloudC",
        name="Config-C",
        region="ru-1",
        is_fz152_compliant=True,
        specs=CriteriaVector(80.0, 8, 32, 500, 99.95, 20.0, 10.0, 8),
    )
    tiny = 1e-7
    targets = {
        CriterionKey.MONTHLY_COST_RUB: (100.0, 0.20),
        CriterionKey.VCPU: (8.0, tiny),
        CriterionKey.RAM_GB: (64.0, 0.60),
        CriterionKey.NVME_GB: (500.0, tiny),
        CriterionKey.ANNUAL_DOWNTIME_MIN: (cfg_a.specs.annual_downtime_min, tiny),
        CriterionKey.LATENCY_MS: (25.0, 0.20),
        CriterionKey.NETWORK_GBPS: (10.0, tiny),
        CriterionKey.SECURITY_SCORE: (8.0, tiny),
    }
    goals = tuple(
        GoalSpec(
            criterion=key,
            target_value=targets[key][0],
            weight=targets[key][1],
            direction=CRITERION_DIRECTIONS[key],
        )
        for key in CriterionKey
    )
    problem = OptimizationProblem(
        goals=goals,
        hard_constraints=HardConstraints(min_nodes=1, max_nodes=1, is_ha_required=False),
        settings=OptimizationSettings(
            mode=OptimizationMode.DISCRETE_SELECTION,
            normalization=NormalizationMethod.PERCENTAGE_TARGET,
            alpha=0.0,
            is_pareto_restoration_enabled=True,
        ),
        catalog=(cfg_a, cfg_b, cfg_c),
    )
    return problem, cfg_a, cfg_b, cfg_c


@pytest.mark.integration
def test_benchmark_2_three_phase_pareto_restoration_selects_c_and_emits_delta() -> None:
    solver = PyomoChebyshevSolver()
    problem, cfg_a, cfg_b, cfg_c = _make_benchmark2_problem()

    # Full 3-phase run deterministically returns Config C with lambda = 0.30
    outcome = solver.solve(problem)
    assert outcome.status == OptimizationStatus.OPTIMAL
    assert outcome.lambda_value == pytest.approx(0.30, abs=1e-5)
    assert len(outcome.selected_nodes) == 1
    assert outcome.selected_nodes[0].server_id == cfg_c.id

    # Verify all 3 configs share Phase-1 optimum lambda = 0.30 in ranking
    ranking_by_id = {item.server_id: item for item in outcome.ranking}
    assert ranking_by_id[cfg_a.id].lambda_value == pytest.approx(0.30, abs=1e-5)
    assert ranking_by_id[cfg_b.id].lambda_value == pytest.approx(0.30, abs=1e-5)
    assert ranking_by_id[cfg_c.id].lambda_value == pytest.approx(0.30, abs=1e-5)

    # Verify complementarity: no criterion simultaneously has undesirable > 0 and desirable > 0
    for dev in outcome.deviations:
        assert min(dev.undesirable_deviation, dev.desirable_deviation) <= 1e-7

    # Starting restoration explicitly from dominated Phase-1 solutions A and B deterministically yields C + ParetoDelta
    denoms, _ = compute_normalization_denominators(
        goals=problem.goals,
        settings=problem.settings,
        constraints=problem.hard_constraints,
        catalog_vectors=[s.specs for s in problem.catalog],
    )
    for dominated in (cfg_a, cfg_b):
        restored_counts, is_restored, delta = solver.restore_pareto_from_phase1(
            problem=problem,
            feasible_catalog=list(problem.catalog),
            phase1_counts={dominated.id: 1},
            denominators=denoms,
        )
        assert restored_counts == {cfg_c.id: 1}
        assert is_restored is True
        assert delta is not None
        assert delta.phase2_lambda == pytest.approx(0.30, abs=1e-5)
        assert CriterionKey.MONTHLY_COST_RUB in delta.improved_criteria
