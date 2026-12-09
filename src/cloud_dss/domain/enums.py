"""Domain enumerations for Cloud-DSS."""

from __future__ import annotations

from enum import StrEnum


class CriterionKey(StrEnum):
    """Eight optimization criteria for cloud infrastructure evaluation."""

    MONTHLY_COST_RUB = "monthly_cost_rub"
    VCPU = "vcpu"
    RAM_GB = "ram_gb"
    NVME_GB = "nvme_gb"
    ANNUAL_DOWNTIME_MIN = "annual_downtime_min"
    LATENCY_MS = "latency_ms"
    NETWORK_GBPS = "network_gbps"
    SECURITY_SCORE = "security_score"


class GoalDirection(StrEnum):
    """Canonical monotonic direction of an optimization goal."""

    LE = "<="
    GE = ">="


class AggregationType(StrEnum):
    """Cluster-level aggregation rule for a criterion."""

    SUM = "sum"
    MAX = "max"
    MIN = "min"


class OptimizationMode(StrEnum):
    """Decision problem formulation mode."""

    CLUSTER_SYNTHESIS = "cluster_synthesis"
    DISCRETE_SELECTION = "discrete_selection"


class NormalizationMethod(StrEnum):
    """Deviation normalization method for Goal Programming."""

    PAYOFF_TABLE = "payoff_table"
    PERCENTAGE_TARGET = "percentage_target"
    CATALOG_RANGE = "catalog_range"


class OptimizationStatus(StrEnum):
    """Outcome status of an optimization run."""

    OPTIMAL = "optimal"
    INFEASIBLE = "infeasible"
    TIME_LIMIT = "time_limit"
    ERROR = "error"


class UserRole(StrEnum):
    """RBAC role for authenticated users."""

    ANALYST = "analyst"
    ADMIN = "admin"


class AnalyticsStatus(StrEnum):
    """Lifecycle status of asynchronous worker analytics for a run."""

    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"
