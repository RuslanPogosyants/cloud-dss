"""Domain port protocols and optimization problem/outcome contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import GoalDirection
from cloud_dss.domain.enums import OptimizationStatus
from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.events import OutboxEnvelope
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.value_objects import CacheStats
from cloud_dss.domain.value_objects import DiscreteRankingItem
from cloud_dss.domain.value_objects import GoalDeviation
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import InfeasibilityReport
from cloud_dss.domain.value_objects import OptimizationSettings
from cloud_dss.domain.value_objects import ParetoDelta
from cloud_dss.domain.value_objects import PayoffTable
from cloud_dss.domain.value_objects import SelectedNode
from cloud_dss.domain.value_objects import TokenPayload


@dataclass(frozen=True, slots=True)
class LinearGoalSpec:
    """Single linear goal for low-level Chebyshev/Extended GP benchmark verification."""

    coefficients: tuple[float, ...]
    target_value: float
    direction: GoalDirection
    weight: float
    normalization_denominator: float


@dataclass(frozen=True, slots=True)
class LinearConstraintSpec:
    """Single linear hard constraint for low-level LP verification."""

    coefficients: tuple[float, ...]
    rhs: float
    direction: GoalDirection


@dataclass(frozen=True, slots=True)
class LinearGPProblem:
    """Low-level continuous linear Goal Programming problem."""

    variable_count: int
    goals: tuple[LinearGoalSpec, ...]
    constraints: tuple[LinearConstraintSpec, ...]
    alpha: float = 0.0


@dataclass(frozen=True, slots=True)
class LinearGPOutcome:
    """Result of solving a low-level linear Goal Programming problem."""

    status: OptimizationStatus
    variables: tuple[float, ...]
    lambda_value: float
    weighted_sum_avg: float
    weighted_deviations: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class OptimizationProblem:
    """Self-contained optimization problem input passed to the solver engine."""

    goals: tuple[GoalSpec, ...]
    hard_constraints: HardConstraints
    settings: OptimizationSettings
    catalog: tuple[ServerConfiguration, ...]
    payoff_table: PayoffTable | None = None
    time_limit_seconds: float = 15.0
    mip_rel_gap: float = 1e-7


@dataclass(frozen=True, slots=True)
class OptimizationOutcome:
    """Complete result returned by the Chebyshev / Extended GP optimization engine."""

    status: OptimizationStatus
    selected_nodes: tuple[SelectedNode, ...]
    achieved_criteria: dict[CriterionKey, float]
    deviations: tuple[GoalDeviation, ...]
    lambda_value: float | None
    weighted_sum_avg: float | None
    lp_relaxation_lambda: float | None
    integrality_gap: float | None
    is_pareto_restored: bool
    pareto_delta: ParetoDelta | None
    ranking: tuple[DiscreteRankingItem, ...]
    payoff_table: PayoffTable | None
    warnings: tuple[str, ...]
    solve_time_ms: float


class AbstractOptimizationEngine(Protocol):
    """Port for the mathematical optimization solver (Pyomo + HiGHS)."""

    def solve(self, problem: OptimizationProblem) -> OptimizationOutcome: ...

    def solve_linear_gp(self, linear_problem: LinearGPProblem) -> LinearGPOutcome: ...

    def compute_payoff_table(self, problem: OptimizationProblem) -> PayoffTable: ...

    def compute_elastic_relaxation(self, problem: OptimizationProblem) -> InfeasibilityReport: ...

    def export_lp_model(self, problem: OptimizationProblem) -> str: ...


class AbstractCache(Protocol):
    """Port for versioned JSON cache (Redis)."""

    async def get_json(self, key: str) -> dict[str, object] | None: ...

    async def set_json(self, key: str, value: dict[str, object], ttl_seconds: int) -> None: ...

    async def delete_by_prefix(self, prefix: str) -> int: ...

    async def get_stats(self) -> CacheStats: ...


class AbstractEventPublisher(Protocol):
    """Port for publishing domain events to the stream broker and user SSE channels."""

    async def publish(self, event: OutboxEnvelope) -> str: ...

    async def notify_sse(self, owner_id: UUID, payload: dict[str, object]) -> None: ...


class AbstractPasswordHasher(Protocol):
    """Port for password hashing and verification (Argon2id)."""

    def hash_password(self, plain_password: str) -> str: ...

    def verify_password(self, plain_password: str, password_hash: str) -> bool: ...


class AbstractTokenService(Protocol):
    """Port for issuing and decoding JWT authentication tokens."""

    def create_access_token(self, user_id: UUID, role: UserRole) -> str: ...

    def decode_access_token(self, token: str) -> TokenPayload: ...
