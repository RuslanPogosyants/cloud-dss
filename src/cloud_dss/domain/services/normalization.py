"""Normalization schemes and SLA-to-downtime transformations."""

from __future__ import annotations

from statistics import median
from typing import Final

from cloud_dss.domain.enums import AggregationType
from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.exceptions import InvariantViolationError
from cloud_dss.domain.value_objects import CRITERION_AGGREGATIONS
from cloud_dss.domain.value_objects import CRITERION_DIRECTIONS
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings
from cloud_dss.domain.value_objects import PayoffTable
from cloud_dss.domain.value_objects import downtime_min_to_sla_percent
from cloud_dss.domain.value_objects import sla_percent_to_downtime_min

DEGENERACY_EPS: Final[float] = 1e-9

__all__ = [
    "CRITERION_AGGREGATIONS",
    "CRITERION_DIRECTIONS",
    "DEGENERACY_EPS",
    "compute_normalization_denominators",
    "downtime_min_to_sla_percent",
    "normalize_weights",
    "sla_percent_to_downtime_min",
]


def normalize_weights(goals: tuple[GoalSpec, ...]) -> dict[CriterionKey, float]:
    """Normalize positive raw weights so their sum equals 1.0."""
    total = sum(goal.weight for goal in goals)
    if total <= 0.0:
        raise InvariantViolationError("sum of goal weights must be > 0")
    return {goal.criterion: goal.weight / total for goal in goals}


def compute_normalization_denominators(
    goals: tuple[GoalSpec, ...],
    settings: OptimizationSettings,
    constraints: HardConstraints,
    catalog_vectors: list[CriteriaVector],
    payoff_table: PayoffTable | None = None,
) -> tuple[dict[CriterionKey, float], tuple[str, ...]]:
    """Compute per-criterion normalization denominators N_k and diagnostic warnings."""
    if settings.normalization == NormalizationMethod.PAYOFF_TABLE:
        if payoff_table is None:
            raise InvariantViolationError("payoff_table is required for PAYOFF_TABLE normalization")
        return _payoff_denominators(goals, payoff_table)
    if settings.normalization == NormalizationMethod.PERCENTAGE_TARGET:
        return _percentage_denominators(goals, catalog_vectors)
    return _catalog_range_denominators(goals, settings.mode, constraints, catalog_vectors)


def _payoff_denominators(
    goals: tuple[GoalSpec, ...],
    payoff_table: PayoffTable,
) -> tuple[dict[CriterionKey, float], tuple[str, ...]]:
    denominators: dict[CriterionKey, float] = {}
    warnings: list[str] = list(payoff_table.warnings)
    for goal in goals:
        key = goal.criterion
        ideal = payoff_table.ideal[key]
        nadir = payoff_table.nadir[key]
        low, high = min(ideal, nadir), max(ideal, nadir)
        if goal.target_value < low - DEGENERACY_EPS or goal.target_value > high + DEGENERACY_EPS:
            warnings.append(f"TargetOutOfPayoffRangeWarning:{key.value}")
        span = abs(nadir - ideal)
        if span > DEGENERACY_EPS:
            denominators[key] = span
        else:
            denominators[key] = max(abs(goal.target_value), abs(ideal), 1.0)
            warnings.append(f"DegenerateCriterionRangeWarning:{key.value}")
    return denominators, tuple(dict.fromkeys(warnings))


def _percentage_denominators(
    goals: tuple[GoalSpec, ...],
    catalog_vectors: list[CriteriaVector],
) -> tuple[dict[CriterionKey, float], tuple[str, ...]]:
    denominators: dict[CriterionKey, float] = {}
    warnings: list[str] = []
    for goal in goals:
        key = goal.criterion
        if abs(goal.target_value) > DEGENERACY_EPS:
            denominators[key] = abs(goal.target_value)
            continue
        values = [vec.get_value(key) for vec in catalog_vectors]
        fallback = max(float(median(values)), 1.0) if values else 1.0
        denominators[key] = fallback
        warnings.append(f"ZeroTargetFallbackWarning:{key.value}")
    return denominators, tuple(warnings)


def _catalog_range_denominators(
    goals: tuple[GoalSpec, ...],
    mode: OptimizationMode,
    constraints: HardConstraints,
    catalog_vectors: list[CriteriaVector],
) -> tuple[dict[CriterionKey, float], tuple[str, ...]]:
    if not catalog_vectors:
        raise InvariantViolationError("catalog_vectors must not be empty for CATALOG_RANGE normalization")
    denominators: dict[CriterionKey, float] = {}
    warnings: list[str] = []
    for goal in goals:
        key = goal.criterion
        values = [vec.get_value(key) for vec in catalog_vectors]
        min_val, max_val = min(values), max(values)
        is_additive_cluster = (
            mode == OptimizationMode.CLUSTER_SYNTHESIS and CRITERION_AGGREGATIONS[key] == AggregationType.SUM
        )
        if is_additive_cluster:
            span = constraints.max_nodes * max_val - constraints.min_nodes * min_val
        else:
            span = max_val - min_val
        if span > DEGENERACY_EPS:
            denominators[key] = span
        else:
            denominators[key] = max(abs(goal.target_value), max_val, 1.0)
            warnings.append(f"DegenerateCriterionRangeWarning:{key.value}")
    return denominators, tuple(warnings)
