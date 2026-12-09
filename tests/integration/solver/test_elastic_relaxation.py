"""Integration tests for Phase-0 Elastic Feasibility Relaxation."""

from __future__ import annotations

from dataclasses import replace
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


def _catalog_all_above_5000() -> tuple[ServerConfiguration, ...]:
    return (
        ServerConfiguration(
            id=uuid4(),
            provider="Yandex Cloud",
            name="yc-16-64",
            region="ru-central1",
            is_fz152_compliant=True,
            specs=CriteriaVector(45_000.0, 16, 64, 1000, 99.95, 10.0, 10.0, 9),
        ),
        ServerConfiguration(
            id=uuid4(),
            provider="Selectel",
            name="sel-32-128",
            region="ru-1",
            is_fz152_compliant=True,
            specs=CriteriaVector(85_000.0, 32, 128, 2000, 99.95, 12.0, 20.0, 9),
        ),
    )


def _goals() -> tuple[GoalSpec, ...]:
    targets = {
        CriterionKey.MONTHLY_COST_RUB: 50_000.0,
        CriterionKey.VCPU: 32.0,
        CriterionKey.RAM_GB: 256.0,
        CriterionKey.NVME_GB: 2000.0,
        CriterionKey.ANNUAL_DOWNTIME_MIN: 262.8,
        CriterionKey.LATENCY_MS: 15.0,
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


def _apply_suggestions(hc: HardConstraints, suggestions: tuple[object, ...]) -> HardConstraints:
    updated = hc
    for sug in suggestions:
        name = getattr(sug, "constraint_name", "")
        val = getattr(sug, "suggested_limit", 0.0)
        if name == "max_monthly_cost_rub":
            updated = replace(updated, max_monthly_cost_rub=float(val))
        elif name == "min_vcpu":
            updated = replace(updated, min_vcpu=int(val))
        elif name == "min_ram_gb":
            updated = replace(updated, min_ram_gb=int(val))
        elif name == "min_nvme_gb":
            updated = replace(updated, min_nvme_gb=int(val))
        elif name == "min_network_gbps":
            updated = replace(updated, min_network_gbps=float(val))
        elif name == "max_latency_ms":
            updated = replace(updated, max_latency_ms=float(val))
        elif name == "max_annual_downtime_min":
            updated = replace(updated, max_annual_downtime_min=float(val))
        elif name == "min_security_score":
            updated = replace(updated, min_security_score=int(val))
        elif name == "max_nodes":
            updated = replace(updated, max_nodes=int(val))
        elif name == "min_distinct_providers":
            updated = replace(updated, min_distinct_providers=int(val))
    return updated


@pytest.mark.integration
def test_elastic_relaxation_resolves_256gb_ram_5000_rub_infeasibility_into_optimal() -> None:
    solver = PyomoChebyshevSolver()
    problem = OptimizationProblem(
        goals=_goals(),
        hard_constraints=HardConstraints(
            max_monthly_cost_rub=5_000.0,  # ALL servers cost > 45_000 RUB!
            min_ram_gb=256,
            min_nodes=2,
            max_nodes=4,
            is_ha_required=True,
        ),
        settings=OptimizationSettings(
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=NormalizationMethod.PAYOFF_TABLE,
        ),
        catalog=_catalog_all_above_5000(),
    )

    infeasible_outcome = solver.solve(problem)
    assert infeasible_outcome.status == OptimizationStatus.INFEASIBLE

    report = solver.compute_elastic_relaxation(problem)
    assert report.is_categorical_empty is False
    assert len(report.suggestions) > 0

    relaxed_hc = _apply_suggestions(problem.hard_constraints, report.suggestions)
    relaxed_problem = OptimizationProblem(
        goals=problem.goals,
        hard_constraints=relaxed_hc,
        settings=problem.settings,
        catalog=problem.catalog,
    )
    resolved_outcome = solver.solve(relaxed_problem)
    assert resolved_outcome.status == OptimizationStatus.OPTIMAL


@pytest.mark.integration
def test_elastic_relaxation_returns_categorical_empty_report_without_milp_crash() -> None:
    solver = PyomoChebyshevSolver()
    problem = OptimizationProblem(
        goals=_goals(),
        hard_constraints=HardConstraints(
            is_fz152_required=True,
            allowed_regions=("nonexistent-mars-1",),
            min_nodes=1,
            max_nodes=3,
        ),
        settings=OptimizationSettings(
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=NormalizationMethod.PAYOFF_TABLE,
        ),
        catalog=_catalog_all_above_5000(),
    )

    report = solver.compute_elastic_relaxation(problem)

    assert report.is_categorical_empty is True
    assert report.suggestions == ()
    assert "категориальным" in report.summary.lower()
