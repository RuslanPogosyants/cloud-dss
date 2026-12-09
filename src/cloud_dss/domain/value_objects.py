"""Pure domain value objects with strict invariant enforcement."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from cloud_dss.domain.enums import AggregationType
from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import GoalDirection
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.exceptions import InvariantViolationError

MINUTES_PER_YEAR: Final[float] = 525_600.0
MAX_CLUSTER_NODES: Final[int] = 100
MIN_SECURITY_SCORE: Final[int] = 1
MAX_SECURITY_SCORE: Final[int] = 10

CRITERION_DIRECTIONS: Final[dict[CriterionKey, GoalDirection]] = {
    CriterionKey.MONTHLY_COST_RUB: GoalDirection.LE,
    CriterionKey.VCPU: GoalDirection.GE,
    CriterionKey.RAM_GB: GoalDirection.GE,
    CriterionKey.NVME_GB: GoalDirection.GE,
    CriterionKey.ANNUAL_DOWNTIME_MIN: GoalDirection.LE,
    CriterionKey.LATENCY_MS: GoalDirection.LE,
    CriterionKey.NETWORK_GBPS: GoalDirection.GE,
    CriterionKey.SECURITY_SCORE: GoalDirection.GE,
}

CRITERION_AGGREGATIONS: Final[dict[CriterionKey, AggregationType]] = {
    CriterionKey.MONTHLY_COST_RUB: AggregationType.SUM,
    CriterionKey.VCPU: AggregationType.SUM,
    CriterionKey.RAM_GB: AggregationType.SUM,
    CriterionKey.NVME_GB: AggregationType.SUM,
    CriterionKey.ANNUAL_DOWNTIME_MIN: AggregationType.MAX,
    CriterionKey.LATENCY_MS: AggregationType.MAX,
    CriterionKey.NETWORK_GBPS: AggregationType.SUM,
    CriterionKey.SECURITY_SCORE: AggregationType.MIN,
}


def require_finite(value: float, field_name: str) -> None:
    """Ensure a numeric value is finite (neither NaN nor Inf)."""
    if not math.isfinite(value):
        raise InvariantViolationError(f"{field_name} must be finite, got {value}")


def sla_percent_to_downtime_min(sla_percent: float) -> float:
    """Convert SLA percentage in (0, 100) to annual downtime in minutes."""
    require_finite(sla_percent, "sla_percent")
    if not (0.0 < sla_percent < 100.0):
        raise InvariantViolationError(f"sla_percent must be in (0, 100), got {sla_percent}")
    return MINUTES_PER_YEAR * (1.0 - sla_percent / 100.0)


def downtime_min_to_sla_percent(downtime_min: float) -> float:
    """Convert annual downtime in minutes in (0, 525_600) to SLA percentage."""
    require_finite(downtime_min, "annual_downtime_min")
    if not (0.0 < downtime_min < MINUTES_PER_YEAR):
        raise InvariantViolationError(f"annual_downtime_min must be in (0, {MINUTES_PER_YEAR}), got {downtime_min}")
    return 100.0 * (1.0 - downtime_min / MINUTES_PER_YEAR)


@dataclass(frozen=True, slots=True)
class CriteriaVector:
    """Technical and economic specification vector of a single cloud server."""

    monthly_cost_rub: float
    vcpu: int
    ram_gb: int
    nvme_gb: int
    sla_percent: float
    latency_ms: float
    network_gbps: float
    security_score: int

    def __post_init__(self) -> None:
        self._validate_numeric_bounds()

    def _validate_numeric_bounds(self) -> None:
        require_finite(self.monthly_cost_rub, "monthly_cost_rub")
        require_finite(self.sla_percent, "sla_percent")
        require_finite(self.latency_ms, "latency_ms")
        require_finite(self.network_gbps, "network_gbps")
        if self.monthly_cost_rub <= 0.0:
            raise InvariantViolationError("monthly_cost_rub must be > 0")
        if self.vcpu <= 0 or self.ram_gb <= 0 or self.nvme_gb <= 0:
            raise InvariantViolationError("vcpu, ram_gb, and nvme_gb must be > 0")
        if not (0.0 < self.sla_percent < 100.0):
            raise InvariantViolationError("sla_percent must be strictly between 0 and 100")
        if self.latency_ms <= 0.0 or self.network_gbps <= 0.0:
            raise InvariantViolationError("latency_ms and network_gbps must be > 0")
        if not (MIN_SECURITY_SCORE <= self.security_score <= MAX_SECURITY_SCORE):
            raise InvariantViolationError("security_score must be in [1, 10]")

    @property
    def annual_downtime_min(self) -> float:
        """Canonical annual downtime in minutes derived from SLA percentage."""
        return sla_percent_to_downtime_min(self.sla_percent)

    def get_value(self, key: CriterionKey) -> float:
        """Extract criterion value in canonical domain units."""
        mapping = self.as_criteria_dict()
        return mapping[key]

    def as_criteria_dict(self) -> dict[CriterionKey, float]:
        """Return all 8 criteria mapped by CriterionKey."""
        return {
            CriterionKey.MONTHLY_COST_RUB: float(self.monthly_cost_rub),
            CriterionKey.VCPU: float(self.vcpu),
            CriterionKey.RAM_GB: float(self.ram_gb),
            CriterionKey.NVME_GB: float(self.nvme_gb),
            CriterionKey.ANNUAL_DOWNTIME_MIN: self.annual_downtime_min,
            CriterionKey.LATENCY_MS: float(self.latency_ms),
            CriterionKey.NETWORK_GBPS: float(self.network_gbps),
            CriterionKey.SECURITY_SCORE: float(self.security_score),
        }


@dataclass(frozen=True, slots=True)
class GoalSpec:
    """Single criterion target, priority weight, and monotonic direction."""

    criterion: CriterionKey
    target_value: float
    weight: float
    direction: GoalDirection

    def __post_init__(self) -> None:
        require_finite(self.target_value, f"{self.criterion.value}.target_value")
        require_finite(self.weight, f"{self.criterion.value}.weight")
        if self.weight <= 0.0:
            raise InvariantViolationError(f"weight for {self.criterion.value} must be > 0")
        expected_dir = CRITERION_DIRECTIONS[self.criterion]
        if self.direction != expected_dir:
            raise InvariantViolationError(
                f"direction for {self.criterion.value} must be {expected_dir.value}, got {self.direction.value}"
            )
        self._validate_target_bounds()

    def _validate_target_bounds(self) -> None:
        if self.criterion == CriterionKey.ANNUAL_DOWNTIME_MIN:
            if not (0.0 < self.target_value < MINUTES_PER_YEAR):
                raise InvariantViolationError("annual_downtime_min target must be in (0, 525600)")
            return
        if self.criterion == CriterionKey.SECURITY_SCORE:
            if not (MIN_SECURITY_SCORE <= self.target_value <= MAX_SECURITY_SCORE):
                raise InvariantViolationError("security_score target must be in [1, 10]")
            return
        if self.target_value < 0.0:
            raise InvariantViolationError(f"{self.criterion.value} target_value must be >= 0")


@dataclass(frozen=True, slots=True)
class HardConstraints:
    """Mandatory feasibility limits for discrete selection or cluster synthesis."""

    max_monthly_cost_rub: float | None = None
    min_vcpu: int | None = None
    min_ram_gb: int | None = None
    min_nvme_gb: int | None = None
    max_annual_downtime_min: float | None = None
    max_latency_ms: float | None = None
    min_network_gbps: float | None = None
    min_security_score: int | None = None
    is_fz152_required: bool = False
    allowed_regions: tuple[str, ...] = ()
    allowed_providers: tuple[str, ...] = ()
    min_nodes: int = 1
    max_nodes: int = 10
    is_ha_required: bool = False
    min_distinct_providers: int = 1

    def __post_init__(self) -> None:
        self._validate_node_bounds()
        self._validate_numeric_limits()

    def _validate_node_bounds(self) -> None:
        if self.min_nodes < 1 or self.max_nodes > MAX_CLUSTER_NODES or self.min_nodes > self.max_nodes:
            msg = f"node bounds must satisfy 1 <= min_nodes <= max_nodes <= {MAX_CLUSTER_NODES}"
            raise InvariantViolationError(msg)
        if self.is_ha_required and self.min_nodes < 2:
            raise InvariantViolationError("is_ha_required=True requires min_nodes >= 2")
        if self.min_distinct_providers < 1 or self.min_distinct_providers > self.max_nodes:
            raise InvariantViolationError("min_distinct_providers must be in [1, max_nodes]")

    def _validate_numeric_limits(self) -> None:
        optional_positive = (
            ("max_monthly_cost_rub", self.max_monthly_cost_rub),
            ("max_latency_ms", self.max_latency_ms),
        )
        for name, val in optional_positive:
            if val is not None:
                require_finite(val, name)
                if val <= 0.0:
                    raise InvariantViolationError(f"{name} must be > 0")
        optional_non_negative: tuple[tuple[str, int | float | None], ...] = (
            ("min_vcpu", self.min_vcpu),
            ("min_ram_gb", self.min_ram_gb),
            ("min_nvme_gb", self.min_nvme_gb),
            ("min_network_gbps", self.min_network_gbps),
        )
        for name, val in optional_non_negative:
            if val is not None:
                require_finite(float(val), name)
                if val < 0:
                    raise InvariantViolationError(f"{name} must be >= 0")
        if self.max_annual_downtime_min is not None:
            require_finite(self.max_annual_downtime_min, "max_annual_downtime_min")
            if not (0.0 < self.max_annual_downtime_min < MINUTES_PER_YEAR):
                raise InvariantViolationError("max_annual_downtime_min must be in (0, 525600)")
        if self.min_security_score is not None and not (
            MIN_SECURITY_SCORE <= self.min_security_score <= MAX_SECURITY_SCORE
        ):
            raise InvariantViolationError("min_security_score must be in [1, 10]")


@dataclass(frozen=True, slots=True)
class OptimizationSettings:
    """Algorithmic formulation settings for Chebyshev / Extended GP."""

    mode: OptimizationMode = OptimizationMode.CLUSTER_SYNTHESIS
    normalization: NormalizationMethod = NormalizationMethod.PAYOFF_TABLE
    alpha: float = 0.0
    is_pareto_restoration_enabled: bool = True

    def __post_init__(self) -> None:
        require_finite(self.alpha, "alpha")
        if not (0.0 <= self.alpha <= 1.0):
            raise InvariantViolationError(f"alpha must be in [0.0, 1.0], got {self.alpha}")


@dataclass(frozen=True, slots=True)
class GoalDeviation:
    """Per-criterion deviation breakdown for a computed decision solution."""

    criterion: CriterionKey
    target_value: float
    achieved_value: float
    undesirable_deviation: float
    desirable_deviation: float
    normalized_weight: float
    normalization_denominator: float
    weighted_deviation: float
    is_bottleneck: bool


@dataclass(frozen=True, slots=True)
class PayoffTable:
    """Lexicographically cleaned payoff matrix with Ideal and Nadir vectors."""

    ideal: dict[CriterionKey, float]
    nadir: dict[CriterionKey, float]
    matrix: dict[CriterionKey, dict[CriterionKey, float]]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SelectedNode:
    """Chosen server type and node count in a synthesized cluster."""

    server_id: UUID
    server_version: int
    provider: str
    name: str
    region: str
    count: int
    unit_cost_rub: float


@dataclass(frozen=True, slots=True)
class DiscreteRankingItem:
    """Evaluation entry for a single server in discrete selection mode."""

    server_id: UUID
    provider: str
    name: str
    region: str
    lambda_value: float
    weighted_sum: float
    monthly_cost_rub: float
    is_pareto_efficient: bool
    weighted_deviations: dict[CriterionKey, float]


@dataclass(frozen=True, slots=True)
class RelaxationSuggestion:
    """Actionable constraint relaxation suggestion produced by Phase-0 Elastic GP."""

    constraint_name: str
    current_limit: float
    suggested_limit: float
    delta: float
    unit: str
    explanation: str


@dataclass(frozen=True, slots=True)
class InfeasibilityReport:
    """Diagnostic report explaining why a scenario is infeasible and how to fix it."""

    is_categorical_empty: bool
    summary: str
    suggestions: tuple[RelaxationSuggestion, ...]


@dataclass(frozen=True, slots=True)
class ParetoDelta:
    """Measured improvement achieved by 3-phase Pareto dominance restoration."""

    phase1_lambda: float
    phase2_lambda: float
    phase1_weighted_sum: float
    phase2_weighted_sum: float
    improved_criteria: dict[CriterionKey, tuple[float, float]]


@dataclass(frozen=True, slots=True)
class RomeroPoint:
    """Single point on the Extended GP Romero alpha frontier."""

    alpha: float
    lambda_value: float
    weighted_sum_avg: float
    total_cost_rub: float
    total_nodes: int


@dataclass(frozen=True, slots=True)
class WeightSensitivityPoint:
    """Solution sensitivity when perturbing one criterion weight by +/- delta%."""

    criterion: CriterionKey
    delta_percent: float
    lambda_value: float
    is_same_cluster: bool
    total_cost_rub: float


@dataclass(frozen=True, slots=True)
class MethodBenchmarkItem:
    """Comparison entry across Chebyshev GP, Extended GP (0.5), and Weighted GP (1.0)."""

    method_name: str
    alpha: float
    lambda_value: float
    weighted_sum_avg: float
    total_cost_rub: float
    total_nodes: int
    is_pareto_restored: bool


@dataclass(frozen=True, slots=True)
class TokenPayload:
    """Decoded authentication token identity claims."""

    user_id: UUID
    role: UserRole


@dataclass(frozen=True, slots=True)
class CacheStats:
    """Operational metrics for the Redis read-model and payoff cache."""

    hits: int
    misses: int
    hit_ratio: float
    key_count: int
