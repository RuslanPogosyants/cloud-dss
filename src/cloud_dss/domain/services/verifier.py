"""Independent Pyomo-free evaluator and verifier for optimization solutions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final
from uuid import UUID

from cloud_dss.domain.enums import AggregationType
from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import GoalDirection
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import OptimizationStatus
from cloud_dss.domain.exceptions import InvariantViolationError
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.ports import OptimizationOutcome
from cloud_dss.domain.ports import OptimizationProblem
from cloud_dss.domain.services.normalization import normalize_weights
from cloud_dss.domain.value_objects import CRITERION_AGGREGATIONS
from cloud_dss.domain.value_objects import GoalDeviation
from cloud_dss.domain.value_objects import GoalSpec

BOTTLENECK_EPS: Final[float] = 1e-6
VERIFY_EPS: Final[float] = 1e-5


@dataclass(frozen=True, slots=True)
class EvaluatedSolution:
    """Exact domain metrics computed directly from integer server counts x*."""

    achieved_criteria: dict[CriterionKey, float]
    deviations: tuple[GoalDeviation, ...]
    lambda_value: float
    weighted_sum_avg: float


@dataclass(frozen=True, slots=True)
class VerificationResult:
    """Independent verification outcome checking constraints, criteria, and lambda."""

    is_valid: bool
    recomputed_lambda: float | None
    recomputed_criteria: dict[CriterionKey, float]
    violations: tuple[str, ...]


def compute_cluster_criteria(
    node_counts: dict[UUID, int],
    catalog_by_id: dict[UUID, ServerConfiguration],
) -> dict[CriterionKey, float]:
    """Compute exact 8 cluster criteria directly from positive integer counts x*."""
    active_items = [(catalog_by_id[sid], count) for sid, count in node_counts.items() if count > 0]
    if not active_items:
        raise InvariantViolationError("cannot evaluate cluster criteria for empty node selection")
    achieved: dict[CriterionKey, float] = {}
    for key in CriterionKey:
        agg = CRITERION_AGGREGATIONS[key]
        if agg == AggregationType.SUM:
            achieved[key] = sum(srv.specs.get_value(key) * count for srv, count in active_items)
        elif agg == AggregationType.MAX:
            achieved[key] = max(srv.specs.get_value(key) for srv, _ in active_items)
        else:
            achieved[key] = min(srv.specs.get_value(key) for srv, _ in active_items)
    return achieved


def evaluate_solution_from_counts(
    node_counts: dict[UUID, int],
    catalog_by_id: dict[UUID, ServerConfiguration],
    goals: tuple[GoalSpec, ...],
    denominators: dict[CriterionKey, float],
) -> EvaluatedSolution:
    """Compute exact achieved criteria, deviations, lambda*, and average z directly from x*."""
    achieved = compute_cluster_criteria(node_counts, catalog_by_id)
    weights = normalize_weights(goals)
    raw_entries: list[tuple[GoalSpec, float, float, float, float, float, float]] = []
    for goal in goals:
        key = goal.criterion
        val = achieved[key]
        denom = denominators[key]
        weight = weights[key]
        if goal.direction == GoalDirection.LE:
            undesirable = max(0.0, val - goal.target_value)
            desirable = max(0.0, goal.target_value - val)
        else:
            undesirable = max(0.0, goal.target_value - val)
            desirable = max(0.0, val - goal.target_value)
        z_k = weight * undesirable / denom
        raw_entries.append((goal, val, undesirable, desirable, weight, denom, z_k))

    lambda_val = max(entry[6] for entry in raw_entries)
    weighted_sum_avg = sum(entry[6] for entry in raw_entries) / len(raw_entries)
    deviations = tuple(
        GoalDeviation(
            criterion=goal.criterion,
            target_value=goal.target_value,
            achieved_value=val,
            undesirable_deviation=undesirable,
            desirable_deviation=desirable,
            normalized_weight=weight,
            normalization_denominator=denom,
            weighted_deviation=z_k,
            is_bottleneck=(lambda_val > BOTTLENECK_EPS) and (lambda_val - z_k <= BOTTLENECK_EPS),
        )
        for goal, val, undesirable, desirable, weight, denom, z_k in raw_entries
    )
    return EvaluatedSolution(
        achieved_criteria=achieved,
        deviations=deviations,
        lambda_value=lambda_val,
        weighted_sum_avg=weighted_sum_avg,
    )


def verify_solution(
    outcome: OptimizationOutcome,
    problem: OptimizationProblem,
    denominators: dict[CriterionKey, float],
) -> VerificationResult:
    """Verify solver outcome independently without Pyomo."""
    if outcome.status != OptimizationStatus.OPTIMAL:
        return VerificationResult(
            is_valid=True,
            recomputed_lambda=None,
            recomputed_criteria={},
            violations=(),
        )
    catalog_by_id = {srv.id: srv for srv in problem.catalog}
    counts: dict[UUID, int] = {}
    violations: list[str] = []
    for node in outcome.selected_nodes:
        if node.count <= 0:
            violations.append(f"non-positive node count for {node.server_id}")
        elif node.server_id not in catalog_by_id:
            violations.append(f"unknown server_id {node.server_id}")
        else:
            counts[node.server_id] = counts.get(node.server_id, 0) + node.count

    if not counts:
        violations.append("no active nodes selected for OPTIMAL outcome")
        return VerificationResult(False, None, {}, tuple(violations))

    evaluated = evaluate_solution_from_counts(counts, catalog_by_id, problem.goals, denominators)
    violations.extend(_check_hard_constraints(counts, catalog_by_id, evaluated.achieved_criteria, problem))
    violations.extend(_check_reported_consistency(outcome, evaluated))
    return VerificationResult(
        is_valid=len(violations) == 0,
        recomputed_lambda=evaluated.lambda_value,
        recomputed_criteria=evaluated.achieved_criteria,
        violations=tuple(violations),
    )


def _check_hard_constraints(
    counts: dict[UUID, int],
    catalog_by_id: dict[UUID, ServerConfiguration],
    achieved: dict[CriterionKey, float],
    problem: OptimizationProblem,
) -> list[str]:
    hc = problem.hard_constraints
    violations: list[str] = []
    total_nodes = sum(counts.values())
    if problem.settings.mode == OptimizationMode.DISCRETE_SELECTION and total_nodes != 1:
        violations.append(f"DISCRETE_SELECTION expected 1 node, got {total_nodes}")
    if total_nodes < hc.min_nodes or total_nodes > hc.max_nodes:
        violations.append(f"total_nodes {total_nodes} outside [{hc.min_nodes}, {hc.max_nodes}]")
    if hc.is_ha_required and total_nodes < 2:
        violations.append(f"is_ha_required violated: total_nodes={total_nodes}")

    providers = {catalog_by_id[sid].provider for sid in counts}
    if len(providers) < hc.min_distinct_providers:
        violations.append(f"distinct providers {len(providers)} < {hc.min_distinct_providers}")

    for sid in counts:
        srv = catalog_by_id[sid]
        if not srv.is_active:
            violations.append(f"inactive server selected: {srv.name}")
        if hc.is_fz152_required and not srv.is_fz152_compliant:
            violations.append(f"non-FZ152 server selected: {srv.name}")
        if hc.allowed_regions and srv.region not in hc.allowed_regions:
            violations.append(f"disallowed region {srv.region} for {srv.name}")
        if hc.allowed_providers and srv.provider not in hc.allowed_providers:
            violations.append(f"disallowed provider {srv.provider} for {srv.name}")

    violations.extend(_check_numeric_hard_limits(achieved, problem))
    return violations


def _check_numeric_hard_limits(
    achieved: dict[CriterionKey, float],
    problem: OptimizationProblem,
) -> list[str]:
    hc = problem.hard_constraints
    violations: list[str] = []
    upper_checks = (
        ("max_monthly_cost_rub", CriterionKey.MONTHLY_COST_RUB, hc.max_monthly_cost_rub),
        ("max_annual_downtime_min", CriterionKey.ANNUAL_DOWNTIME_MIN, hc.max_annual_downtime_min),
        ("max_latency_ms", CriterionKey.LATENCY_MS, hc.max_latency_ms),
    )
    for label, key, limit in upper_checks:
        if limit is not None and achieved[key] > limit + VERIFY_EPS:
            violations.append(f"{label} violated: {achieved[key]:.4f} > {limit:.4f}")

    lower_checks: tuple[tuple[str, CriterionKey, int | float | None], ...] = (
        ("min_vcpu", CriterionKey.VCPU, hc.min_vcpu),
        ("min_ram_gb", CriterionKey.RAM_GB, hc.min_ram_gb),
        ("min_nvme_gb", CriterionKey.NVME_GB, hc.min_nvme_gb),
        ("min_network_gbps", CriterionKey.NETWORK_GBPS, hc.min_network_gbps),
        ("min_security_score", CriterionKey.SECURITY_SCORE, hc.min_security_score),
    )
    for label, key, limit in lower_checks:
        if limit is not None and achieved[key] < float(limit) - VERIFY_EPS:
            violations.append(f"{label} violated: {achieved[key]:.4f} < {float(limit):.4f}")
    return violations


def _check_reported_consistency(
    outcome: OptimizationOutcome,
    evaluated: EvaluatedSolution,
) -> list[str]:
    violations: list[str] = []
    for key in CriterionKey:
        reported = outcome.achieved_criteria.get(key)
        expected = evaluated.achieved_criteria[key]
        if reported is None or abs(reported - expected) > VERIFY_EPS * max(1.0, abs(expected)):
            violations.append(f"achieved criterion mismatch for {key.value}: reported={reported}, expected={expected}")
    if outcome.lambda_value is None or abs(outcome.lambda_value - evaluated.lambda_value) > VERIFY_EPS:
        violations.append(f"lambda mismatch: reported={outcome.lambda_value}, expected={evaluated.lambda_value}")
    return violations
