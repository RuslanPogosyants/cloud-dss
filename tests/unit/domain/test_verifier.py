"""Unit tests for independent Pyomo-free solution verifier."""

from __future__ import annotations

from uuid import uuid4

import pytest

from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import OptimizationStatus
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.ports import OptimizationOutcome
from cloud_dss.domain.ports import OptimizationProblem
from cloud_dss.domain.services.verifier import evaluate_solution_from_counts
from cloud_dss.domain.services.verifier import verify_solution
from cloud_dss.domain.value_objects import CRITERION_DIRECTIONS
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings
from cloud_dss.domain.value_objects import SelectedNode


def _make_catalog() -> tuple[ServerConfiguration, ServerConfiguration]:
    s1 = ServerConfiguration(
        id=uuid4(),
        provider="Yandex Cloud",
        name="yc-1",
        region="ru-central1",
        is_fz152_compliant=True,
        specs=CriteriaVector(30_000.0, 8, 32, 500, 99.95, 12.0, 10.0, 9),
    )
    s2 = ServerConfiguration(
        id=uuid4(),
        provider="Selectel",
        name="sel-2",
        region="ru-1",
        is_fz152_compliant=True,
        specs=CriteriaVector(20_000.0, 4, 16, 250, 99.90, 20.0, 5.0, 7),
    )
    return s1, s2


def _make_goals() -> tuple[GoalSpec, ...]:
    targets = {
        CriterionKey.MONTHLY_COST_RUB: 50_000.0,
        CriterionKey.VCPU: 12.0,
        CriterionKey.RAM_GB: 48.0,
        CriterionKey.NVME_GB: 750.0,
        CriterionKey.ANNUAL_DOWNTIME_MIN: 262.8,
        CriterionKey.LATENCY_MS: 15.0,
        CriterionKey.NETWORK_GBPS: 15.0,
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


def _denominators() -> dict[CriterionKey, float]:
    return {
        CriterionKey.MONTHLY_COST_RUB: 50_000.0,
        CriterionKey.VCPU: 12.0,
        CriterionKey.RAM_GB: 48.0,
        CriterionKey.NVME_GB: 750.0,
        CriterionKey.ANNUAL_DOWNTIME_MIN: 262.8,
        CriterionKey.LATENCY_MS: 15.0,
        CriterionKey.NETWORK_GBPS: 15.0,
        CriterionKey.SECURITY_SCORE: 8.0,
    }


def _build_valid_outcome(
    s1: ServerConfiguration,
    s2: ServerConfiguration,
) -> tuple[OptimizationProblem, OptimizationOutcome]:
    goals = _make_goals()
    problem = OptimizationProblem(
        goals=goals,
        hard_constraints=HardConstraints(
            max_monthly_cost_rub=60_000.0,
            min_vcpu=10,
            min_nodes=2,
            max_nodes=4,
            is_ha_required=True,
            min_distinct_providers=2,
        ),
        settings=OptimizationSettings(
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=NormalizationMethod.PERCENTAGE_TARGET,
        ),
        catalog=(s1, s2),
    )
    evaluated = evaluate_solution_from_counts(
        node_counts={s1.id: 1, s2.id: 1},
        catalog_by_id={s1.id: s1, s2.id: s2},
        goals=goals,
        denominators=_denominators(),
    )
    outcome = OptimizationOutcome(
        status=OptimizationStatus.OPTIMAL,
        selected_nodes=(
            SelectedNode(s1.id, s1.version_number, s1.provider, s1.name, s1.region, 1, s1.specs.monthly_cost_rub),
            SelectedNode(s2.id, s2.version_number, s2.provider, s2.name, s2.region, 1, s2.specs.monthly_cost_rub),
        ),
        achieved_criteria=evaluated.achieved_criteria,
        deviations=evaluated.deviations,
        lambda_value=evaluated.lambda_value,
        weighted_sum_avg=evaluated.weighted_sum_avg,
        lp_relaxation_lambda=0.0,
        integrality_gap=0.0,
        is_pareto_restored=False,
        pareto_delta=None,
        ranking=(),
        payoff_table=None,
        warnings=(),
        solve_time_ms=10.0,
    )
    return problem, outcome


def test_verifier_accepts_valid_cluster_solution_when_all_constraints_and_lambda_match() -> None:
    s1, s2 = _make_catalog()
    problem, outcome = _build_valid_outcome(s1, s2)

    result = verify_solution(outcome=outcome, problem=problem, denominators=_denominators())

    assert result.is_valid is True
    assert result.violations == ()
    assert result.recomputed_lambda == pytest.approx(outcome.lambda_value or 0.0, abs=1e-9)
    assert outcome.achieved_criteria[CriterionKey.LATENCY_MS] == pytest.approx(20.0)
    assert outcome.achieved_criteria[CriterionKey.SECURITY_SCORE] == pytest.approx(7.0)


def test_verifier_catches_forged_auxiliary_slack_in_latency_and_security() -> None:
    s1, s2 = _make_catalog()
    problem, outcome = _build_valid_outcome(s1, s2)
    forged_achieved = dict(outcome.achieved_criteria)
    forged_achieved[CriterionKey.LATENCY_MS] = 25.0  # artificial solver slack above true max 20.0
    forged_achieved[CriterionKey.SECURITY_SCORE] = 6.0  # artificial solver slack below true min 7.0
    forged = OptimizationOutcome(
        status=outcome.status,
        selected_nodes=outcome.selected_nodes,
        achieved_criteria=forged_achieved,
        deviations=outcome.deviations,
        lambda_value=outcome.lambda_value,
        weighted_sum_avg=outcome.weighted_sum_avg,
        lp_relaxation_lambda=outcome.lp_relaxation_lambda,
        integrality_gap=outcome.integrality_gap,
        is_pareto_restored=False,
        pareto_delta=None,
        ranking=(),
        payoff_table=None,
        warnings=(),
        solve_time_ms=10.0,
    )

    result = verify_solution(outcome=forged, problem=problem, denominators=_denominators())

    assert result.is_valid is False
    assert any("latency_ms" in v for v in result.violations)
    assert any("security_score" in v for v in result.violations)


def test_verifier_catches_budget_violation_and_wrong_lambda() -> None:
    s1, s2 = _make_catalog()
    problem, outcome = _build_valid_outcome(s1, s2)
    tight_problem = OptimizationProblem(
        goals=problem.goals,
        hard_constraints=HardConstraints(
            max_monthly_cost_rub=40_000.0,  # actual cluster costs 50_000
            min_nodes=2,
            max_nodes=4,
            is_ha_required=True,
        ),
        settings=problem.settings,
        catalog=problem.catalog,
    )
    wrong_lambda_outcome = OptimizationOutcome(
        status=outcome.status,
        selected_nodes=outcome.selected_nodes,
        achieved_criteria=outcome.achieved_criteria,
        deviations=outcome.deviations,
        lambda_value=0.999,
        weighted_sum_avg=outcome.weighted_sum_avg,
        lp_relaxation_lambda=outcome.lp_relaxation_lambda,
        integrality_gap=outcome.integrality_gap,
        is_pareto_restored=False,
        pareto_delta=None,
        ranking=(),
        payoff_table=None,
        warnings=(),
        solve_time_ms=10.0,
    )

    result = verify_solution(outcome=wrong_lambda_outcome, problem=tight_problem, denominators=_denominators())

    assert result.is_valid is False
    assert any("max_monthly_cost_rub" in v for v in result.violations)
    assert any("lambda" in v for v in result.violations)
