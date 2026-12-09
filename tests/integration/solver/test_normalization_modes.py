"""Integration tests for all 3 normalization modes and cleaned Payoff Table."""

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
from cloud_dss.domain.value_objects import CRITERION_DIRECTIONS
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings


def _catalog_with_constant_security() -> tuple[ServerConfiguration, ...]:
    return (
        ServerConfiguration(
            id=uuid4(),
            provider="Yandex Cloud",
            name="yc-1",
            region="ru-central1",
            is_fz152_compliant=True,
            specs=CriteriaVector(25_000.0, 8, 32, 400, 99.95, 10.0, 10.0, 8),
        ),
        ServerConfiguration(
            id=uuid4(),
            provider="Selectel",
            name="sel-2",
            region="ru-1",
            is_fz152_compliant=True,
            specs=CriteriaVector(60_000.0, 16, 64, 1200, 99.99, 6.0, 25.0, 8),
        ),
    )


def _goals(cost_target: float = 50_000.0) -> tuple[GoalSpec, ...]:
    targets = {
        CriterionKey.MONTHLY_COST_RUB: cost_target,
        CriterionKey.VCPU: 16.0,
        CriterionKey.RAM_GB: 64.0,
        CriterionKey.NVME_GB: 1000.0,
        CriterionKey.ANNUAL_DOWNTIME_MIN: 262.8,
        CriterionKey.LATENCY_MS: 8.0,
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


@pytest.mark.integration
def test_payoff_table_handles_degenerate_criterion_and_out_of_range_target() -> None:
    solver = PyomoChebyshevSolver()
    catalog = _catalog_with_constant_security()
    problem = OptimizationProblem(
        goals=_goals(cost_target=10_000.0),  # below minimum feasible cost (25_000)
        hard_constraints=HardConstraints(min_nodes=1, max_nodes=3),
        settings=OptimizationSettings(
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=NormalizationMethod.PAYOFF_TABLE,
        ),
        catalog=catalog,
    )

    outcome = solver.solve(problem)

    assert outcome.status == OptimizationStatus.OPTIMAL
    assert outcome.payoff_table is not None
    assert outcome.payoff_table.ideal[CriterionKey.SECURITY_SCORE] == pytest.approx(8.0)
    assert outcome.payoff_table.nadir[CriterionKey.SECURITY_SCORE] == pytest.approx(8.0)
    assert any("DegenerateCriterionRangeWarning:security_score" in w for w in outcome.warnings)
    assert any("TargetOutOfPayoffRangeWarning:monthly_cost_rub" in w for w in outcome.warnings)
    assert outcome.lambda_value is not None
    assert outcome.lambda_value < 10.0  # no 1e-6 blowup!


@pytest.mark.integration
@pytest.mark.parametrize(
    ("method", "cost_target", "expected_warning"),
    [
        (NormalizationMethod.PERCENTAGE_TARGET, 0.0, "ZeroTargetFallbackWarning:monthly_cost_rub"),
        (NormalizationMethod.CATALOG_RANGE, 50_000.0, "DegenerateCriterionRangeWarning:security_score"),
    ],
)
def test_percentage_and_catalog_range_modes_solve_cleanly(
    method: NormalizationMethod,
    cost_target: float,
    expected_warning: str,
) -> None:
    solver = PyomoChebyshevSolver()
    catalog = _catalog_with_constant_security()
    problem = OptimizationProblem(
        goals=_goals(cost_target=cost_target),
        hard_constraints=HardConstraints(min_nodes=1, max_nodes=3),
        settings=OptimizationSettings(
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=method,
        ),
        catalog=catalog,
    )

    outcome = solver.solve(problem)

    assert outcome.status == OptimizationStatus.OPTIMAL
    assert any(expected_warning in w for w in outcome.warnings)
