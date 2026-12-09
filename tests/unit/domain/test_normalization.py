"""Unit tests for SLA-to-downtime transform and normalization schemes."""

from __future__ import annotations

import pytest

from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.exceptions import InvariantViolationError
from cloud_dss.domain.services.normalization import CRITERION_DIRECTIONS
from cloud_dss.domain.services.normalization import compute_normalization_denominators
from cloud_dss.domain.services.normalization import downtime_min_to_sla_percent
from cloud_dss.domain.services.normalization import normalize_weights
from cloud_dss.domain.services.normalization import sla_percent_to_downtime_min
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings
from cloud_dss.domain.value_objects import PayoffTable


@pytest.mark.parametrize(
    ("sla_percent", "expected_downtime_min"),
    [
        (99.90, 525.6),
        (99.95, 262.8),
        (99.99, 52.56),
    ],
)
def test_sla_downtime_roundtrip_matches_canonical_formula_when_valid(
    sla_percent: float,
    expected_downtime_min: float,
) -> None:
    downtime = sla_percent_to_downtime_min(sla_percent)
    recovered_sla = downtime_min_to_sla_percent(downtime)

    assert downtime == pytest.approx(expected_downtime_min, abs=1e-6)
    assert recovered_sla == pytest.approx(sla_percent, abs=1e-6)


@pytest.mark.parametrize("bad_sla", [0.0, -1.0, 100.0, 101.0])
def test_sla_to_downtime_raises_error_when_out_of_range(bad_sla: float) -> None:
    with pytest.raises(InvariantViolationError):
        sla_percent_to_downtime_min(bad_sla)


def _make_goals(
    *,
    cost_target: float = 100_000.0,
    vcpu_target: float = 16.0,
) -> tuple[GoalSpec, ...]:
    targets: dict[CriterionKey, float] = {
        CriterionKey.MONTHLY_COST_RUB: cost_target,
        CriterionKey.VCPU: vcpu_target,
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
            weight=2.0 if key == CriterionKey.MONTHLY_COST_RUB else 1.0,
            direction=CRITERION_DIRECTIONS[key],
        )
        for key in CriterionKey
    )


def test_normalize_weights_sums_to_one_when_raw_weights_unnormalized() -> None:
    goals = _make_goals()

    weights = normalize_weights(goals)

    assert sum(weights.values()) == pytest.approx(1.0, abs=1e-12)
    assert weights[CriterionKey.MONTHLY_COST_RUB] == pytest.approx(2.0 / 9.0, abs=1e-12)


def test_payoff_denominators_use_safe_fallback_and_warn_when_criterion_degenerate() -> None:
    goals = _make_goals(cost_target=50_000.0)
    ideal = dict.fromkeys(CriterionKey, 10.0)
    nadir = dict.fromkeys(CriterionKey, 20.0)
    ideal[CriterionKey.SECURITY_SCORE] = 8.0
    nadir[CriterionKey.SECURITY_SCORE] = 8.0  # degenerate range = 0
    ideal[CriterionKey.MONTHLY_COST_RUB] = 80_000.0
    nadir[CriterionKey.MONTHLY_COST_RUB] = 200_000.0  # target 50_000 outside [80k, 200k]
    payoff = PayoffTable(ideal=ideal, nadir=nadir, matrix={})

    denoms, warnings = compute_normalization_denominators(
        goals=goals,
        settings=OptimizationSettings(
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=NormalizationMethod.PAYOFF_TABLE,
        ),
        constraints=HardConstraints(min_nodes=1, max_nodes=4),
        catalog_vectors=[],
        payoff_table=payoff,
    )

    assert denoms[CriterionKey.SECURITY_SCORE] == pytest.approx(8.0, abs=1e-9)
    assert denoms[CriterionKey.MONTHLY_COST_RUB] == pytest.approx(120_000.0, abs=1e-9)
    assert any("DegenerateCriterionRangeWarning" in w and "security_score" in w for w in warnings)
    assert any("TargetOutOfPayoffRangeWarning" in w and "monthly_cost_rub" in w for w in warnings)


def test_percentage_denominators_use_median_fallback_when_target_is_zero() -> None:
    goals = _make_goals(cost_target=0.0)
    vectors = [
        CriteriaVector(20_000.0, 4, 16, 200, 99.9, 20.0, 5.0, 7),
        CriteriaVector(40_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 9),
    ]

    denoms, warnings = compute_normalization_denominators(
        goals=goals,
        settings=OptimizationSettings(
            mode=OptimizationMode.DISCRETE_SELECTION,
            normalization=NormalizationMethod.PERCENTAGE_TARGET,
        ),
        constraints=HardConstraints(min_nodes=1, max_nodes=1),
        catalog_vectors=vectors,
        payoff_table=None,
    )

    assert denoms[CriterionKey.MONTHLY_COST_RUB] == pytest.approx(30_000.0, abs=1e-9)
    assert any("ZeroTargetFallbackWarning" in w for w in warnings)


def test_catalog_range_denominators_scale_additive_criteria_by_node_bounds_in_cluster_mode() -> None:
    goals = _make_goals()
    vectors = [
        CriteriaVector(10_000.0, 4, 16, 200, 99.9, 25.0, 5.0, 6),
        CriteriaVector(30_000.0, 16, 64, 1000, 99.99, 5.0, 20.0, 9),
    ]

    denoms, warnings = compute_normalization_denominators(
        goals=goals,
        settings=OptimizationSettings(
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=NormalizationMethod.CATALOG_RANGE,
        ),
        constraints=HardConstraints(min_nodes=2, max_nodes=5),
        catalog_vectors=vectors,
        payoff_table=None,
    )

    assert denoms[CriterionKey.MONTHLY_COST_RUB] == pytest.approx(5 * 30_000.0 - 2 * 10_000.0, abs=1e-9)
    assert denoms[CriterionKey.LATENCY_MS] == pytest.approx(25.0 - 5.0, abs=1e-9)
    assert denoms[CriterionKey.SECURITY_SCORE] == pytest.approx(9.0 - 6.0, abs=1e-9)
    assert warnings == ()
