"""Unit tests for domain value object invariants and NaN/Inf protection."""

from __future__ import annotations

import math
from collections.abc import Callable

import pytest

from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import GoalDirection
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.exceptions import InvariantViolationError
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings


def _valid_criteria_vector() -> CriteriaVector:
    return CriteriaVector(
        monthly_cost_rub=25_000.0,
        vcpu=8,
        ram_gb=32,
        nvme_gb=500,
        sla_percent=99.95,
        latency_ms=12.0,
        network_gbps=10.0,
        security_score=8,
    )


def test_criteria_vector_computes_annual_downtime_when_valid() -> None:
    vec = _valid_criteria_vector()

    assert vec.annual_downtime_min == pytest.approx(262.8, abs=1e-6)
    assert vec.get_value(CriterionKey.ANNUAL_DOWNTIME_MIN) == pytest.approx(262.8, abs=1e-6)


@pytest.mark.parametrize(
    ("field_name", "bad_value"),
    [
        ("monthly_cost_rub", 0.0),
        ("monthly_cost_rub", -100.0),
        ("monthly_cost_rub", math.nan),
        ("monthly_cost_rub", math.inf),
        ("vcpu", 0),
        ("ram_gb", -8),
        ("nvme_gb", 0),
        ("sla_percent", 0.0),
        ("sla_percent", 100.0),
        ("sla_percent", 100.5),
        ("sla_percent", math.nan),
        ("latency_ms", 0.0),
        ("latency_ms", math.inf),
        ("network_gbps", -1.0),
        ("security_score", 0),
        ("security_score", 11),
    ],
)
def test_criteria_vector_raises_invariant_error_when_field_out_of_bounds_or_non_finite(
    field_name: str,
    bad_value: float | int,
) -> None:
    kwargs: dict[str, float | int] = {
        "monthly_cost_rub": 25_000.0,
        "vcpu": 8,
        "ram_gb": 32,
        "nvme_gb": 500,
        "sla_percent": 99.95,
        "latency_ms": 12.0,
        "network_gbps": 10.0,
        "security_score": 8,
    }
    kwargs[field_name] = bad_value

    with pytest.raises(InvariantViolationError):
        CriteriaVector(
            monthly_cost_rub=float(kwargs["monthly_cost_rub"]),
            vcpu=int(kwargs["vcpu"]),
            ram_gb=int(kwargs["ram_gb"]),
            nvme_gb=int(kwargs["nvme_gb"]),
            sla_percent=float(kwargs["sla_percent"]),
            latency_ms=float(kwargs["latency_ms"]),
            network_gbps=float(kwargs["network_gbps"]),
            security_score=int(kwargs["security_score"]),
        )


@pytest.mark.parametrize(
    ("criterion", "target", "weight", "direction"),
    [
        (CriterionKey.MONTHLY_COST_RUB, 100_000.0, 0.0, GoalDirection.LE),
        (CriterionKey.MONTHLY_COST_RUB, 100_000.0, -0.5, GoalDirection.LE),
        (CriterionKey.MONTHLY_COST_RUB, math.nan, 1.0, GoalDirection.LE),
        (CriterionKey.MONTHLY_COST_RUB, 100_000.0, math.inf, GoalDirection.LE),
        (CriterionKey.MONTHLY_COST_RUB, 100_000.0, 1.0, GoalDirection.GE),
        (CriterionKey.VCPU, 16.0, 1.0, GoalDirection.LE),
        (CriterionKey.ANNUAL_DOWNTIME_MIN, 0.0, 1.0, GoalDirection.LE),
        (CriterionKey.ANNUAL_DOWNTIME_MIN, 525_600.0, 1.0, GoalDirection.LE),
        (CriterionKey.SECURITY_SCORE, 0.0, 1.0, GoalDirection.GE),
        (CriterionKey.SECURITY_SCORE, 11.0, 1.0, GoalDirection.GE),
    ],
)
def test_goal_spec_raises_invariant_error_when_invalid(
    criterion: CriterionKey,
    target: float,
    weight: float,
    direction: GoalDirection,
) -> None:
    with pytest.raises(InvariantViolationError):
        GoalSpec(
            criterion=criterion,
            target_value=target,
            weight=weight,
            direction=direction,
        )


@pytest.mark.parametrize(
    "factory",
    [
        lambda: HardConstraints(min_nodes=5, max_nodes=2),
        lambda: HardConstraints(min_nodes=0, max_nodes=5),
        lambda: HardConstraints(min_nodes=1, max_nodes=101),
        lambda: HardConstraints(min_nodes=1, max_nodes=5, is_ha_required=True),
        lambda: HardConstraints(min_nodes=1, max_nodes=2, min_distinct_providers=3),
        lambda: HardConstraints(max_monthly_cost_rub=-1.0),
        lambda: HardConstraints(max_monthly_cost_rub=math.inf),
        lambda: HardConstraints(max_annual_downtime_min=0.0),
        lambda: HardConstraints(max_annual_downtime_min=525_600.0),
        lambda: HardConstraints(min_security_score=12),
    ],
)
def test_hard_constraints_raises_invariant_error_when_violated(
    factory: Callable[[], HardConstraints],
) -> None:
    with pytest.raises(InvariantViolationError):
        factory()


@pytest.mark.parametrize("bad_alpha", [-0.01, 1.01, math.nan, math.inf])
def test_optimization_settings_raises_invariant_error_when_alpha_invalid(bad_alpha: float) -> None:
    with pytest.raises(InvariantViolationError):
        OptimizationSettings(
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=NormalizationMethod.PAYOFF_TABLE,
            alpha=bad_alpha,
        )
