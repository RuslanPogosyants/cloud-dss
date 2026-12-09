"""Domain aggregates and entities with strict invariant enforcement."""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from typing import Final
from uuid import UUID

from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import OptimizationStatus
from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.events import DomainEvent
from cloud_dss.domain.events import OptimizationCompleted
from cloud_dss.domain.events import ParetoDominanceRestored
from cloud_dss.domain.events import ScenarioConfigurationUpdated
from cloud_dss.domain.events import ScenarioInfeasibleDetected
from cloud_dss.domain.events import ScenarioInvalidatedByCatalogChange
from cloud_dss.domain.events import ServerConfigurationArchived
from cloud_dss.domain.events import ServerConfigurationChanged
from cloud_dss.domain.events import UserProfileUpdated
from cloud_dss.domain.exceptions import InvariantViolationError
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import DiscreteRankingItem
from cloud_dss.domain.value_objects import GoalDeviation
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings
from cloud_dss.domain.value_objects import ParetoDelta
from cloud_dss.domain.value_objects import PayoffTable
from cloud_dss.domain.value_objects import SelectedNode

EXPECTED_CRITERIA_COUNT: Final[int] = len(CriterionKey)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _require_non_empty(value: str, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise InvariantViolationError(f"{field_name} must not be empty")
    return stripped


@dataclass(frozen=True, slots=True)
class ServerSpecUpdate:
    """Grouped server specification update fields."""

    provider: str
    name: str
    region: str
    is_fz152_compliant: bool
    specs: CriteriaVector


@dataclass(frozen=True, slots=True)
class ScenarioConfigUpdate:
    """Grouped scenario configuration update fields."""

    title: str
    description: str
    goals: tuple[GoalSpec, ...]
    hard_constraints: HardConstraints
    settings: OptimizationSettings


@dataclass(frozen=True, slots=True)
class UserProfileUpdate:
    """Grouped user profile update fields."""

    full_name: str
    default_normalization: NormalizationMethod
    default_mode: OptimizationMode


@dataclass(slots=True)
class ServerConfiguration:
    """Aggregate root representing a single cloud server tariff in the catalog."""

    id: UUID
    provider: str
    name: str
    region: str
    is_fz152_compliant: bool
    specs: CriteriaVector
    is_active: bool = True
    version_number: int = 1
    updated_at: datetime = field(default_factory=_utc_now)
    events: list[DomainEvent] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        self.provider = _require_non_empty(self.provider, "provider")
        self.name = _require_non_empty(self.name, "name")
        self.region = _require_non_empty(self.region, "region")
        if self.version_number < 1:
            raise InvariantViolationError("version_number must be >= 1")

    def update_specs(self, update: ServerSpecUpdate, correlation_id: UUID) -> None:
        """Apply updated specifications, bump version, and emit change event."""
        self.provider = _require_non_empty(update.provider, "provider")
        self.name = _require_non_empty(update.name, "name")
        self.region = _require_non_empty(update.region, "region")
        self.is_fz152_compliant = update.is_fz152_compliant
        self.specs = update.specs
        self.version_number += 1
        self.updated_at = _utc_now()
        self.events.append(
            ServerConfigurationChanged(
                correlation_id=correlation_id,
                aggregate_type="ServerConfiguration",
                aggregate_id=self.id,
                server_id=self.id,
                new_version_number=self.version_number,
            )
        )

    def archive(self, correlation_id: UUID) -> None:
        """Soft-delete server from active catalog, bump version, and emit archive event."""
        self.is_active = False
        self.version_number += 1
        self.updated_at = _utc_now()
        self.events.append(
            ServerConfigurationArchived(
                correlation_id=correlation_id,
                aggregate_type="ServerConfiguration",
                aggregate_id=self.id,
                server_id=self.id,
                new_version_number=self.version_number,
            )
        )

    def collect_new_events(self) -> list[DomainEvent]:
        """Drain and return pending domain events."""
        drained = list(self.events)
        self.events.clear()
        return drained


@dataclass(slots=True)
class OptimizationRun:
    """Entity recording an immutable execution result for a DecisionScenario."""

    id: UUID
    scenario_id: UUID
    owner_id: UUID
    status: OptimizationStatus
    mode: OptimizationMode
    normalization: NormalizationMethod
    alpha: float
    lambda_value: float | None
    lp_relaxation_lambda: float | None
    integrality_gap: float | None
    is_pareto_restored: bool
    pareto_delta: ParetoDelta | None
    input_snapshot: dict[str, object]
    selected_nodes: tuple[SelectedNode, ...]
    achieved_criteria: dict[CriterionKey, float]
    deviations: tuple[GoalDeviation, ...]
    ranking: tuple[DiscreteRankingItem, ...]
    payoff_table: PayoffTable | None
    warnings: tuple[str, ...]
    solve_time_ms: float
    correlation_id: UUID
    created_at: datetime = field(default_factory=_utc_now)


@dataclass(slots=True)
class DecisionScenario:
    """Aggregate root encapsulating user goals, hard constraints, and run state."""

    id: UUID
    owner_id: UUID
    title: str
    description: str
    goals: tuple[GoalSpec, ...]
    hard_constraints: HardConstraints
    settings: OptimizationSettings
    is_stale: bool = False
    stale_reason: str | None = None
    latest_run_id: UUID | None = None
    version_number: int = 1
    created_at: datetime = field(default_factory=_utc_now)
    updated_at: datetime = field(default_factory=_utc_now)
    events: list[DomainEvent] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        self.title = _require_non_empty(self.title, "title")
        self._validate_scenario_invariants(self.goals, self.hard_constraints, self.settings)

    @staticmethod
    def _validate_scenario_invariants(
        goals: tuple[GoalSpec, ...],
        constraints: HardConstraints,
        settings: OptimizationSettings,
    ) -> None:
        if len(goals) != EXPECTED_CRITERIA_COUNT:
            raise InvariantViolationError(f"scenario must define exactly {EXPECTED_CRITERIA_COUNT} goals")
        unique_keys = {goal.criterion for goal in goals}
        if len(unique_keys) != EXPECTED_CRITERIA_COUNT:
            raise InvariantViolationError("scenario goals must have 8 unique CriterionKey entries")
        if settings.mode == OptimizationMode.DISCRETE_SELECTION:
            is_invalid_discrete = (
                constraints.min_nodes != 1
                or constraints.max_nodes != 1
                or constraints.is_ha_required
                or constraints.min_distinct_providers != 1
            )
            if is_invalid_discrete:
                raise InvariantViolationError(
                    "DISCRETE_SELECTION requires min_nodes=1, max_nodes=1, "
                    "is_ha_required=False, and min_distinct_providers=1"
                )

    def update_configuration(self, update: ScenarioConfigUpdate, correlation_id: UUID) -> None:
        """Update scenario configuration, mark it stale, and emit update event."""
        new_title = _require_non_empty(update.title, "title")
        self._validate_scenario_invariants(update.goals, update.hard_constraints, update.settings)
        self.title = new_title
        self.description = update.description
        self.goals = update.goals
        self.hard_constraints = update.hard_constraints
        self.settings = update.settings
        self.is_stale = True
        self.stale_reason = "Параметры сценария изменены"
        self.version_number += 1
        self.updated_at = _utc_now()
        self.events.append(
            ScenarioConfigurationUpdated(
                correlation_id=correlation_id,
                aggregate_type="DecisionScenario",
                aggregate_id=self.id,
                owner_id=self.owner_id,
                scenario_id=self.id,
            )
        )

    def record_optimization_run(self, run: OptimizationRun, correlation_id: UUID) -> None:
        """Link a completed optimization run and emit appropriate domain events."""
        self.is_stale = False
        self.stale_reason = None
        self.latest_run_id = run.id
        self.version_number += 1
        self.updated_at = _utc_now()
        if run.status == OptimizationStatus.INFEASIBLE:
            self.events.append(
                ScenarioInfeasibleDetected(
                    correlation_id=correlation_id,
                    aggregate_type="DecisionScenario",
                    aggregate_id=self.id,
                    owner_id=self.owner_id,
                    run_id=run.id,
                    scenario_id=self.id,
                )
            )
            return
        self.events.append(
            OptimizationCompleted(
                correlation_id=correlation_id,
                aggregate_type="DecisionScenario",
                aggregate_id=self.id,
                owner_id=self.owner_id,
                run_id=run.id,
                scenario_id=self.id,
                lambda_value=run.lambda_value if run.lambda_value is not None else 0.0,
            )
        )
        if run.is_pareto_restored and run.pareto_delta is not None:
            self.events.append(
                ParetoDominanceRestored(
                    correlation_id=correlation_id,
                    aggregate_type="DecisionScenario",
                    aggregate_id=self.id,
                    owner_id=self.owner_id,
                    run_id=run.id,
                    scenario_id=self.id,
                    pareto_delta=run.pareto_delta,
                )
            )

    def mark_stale_from_catalog(
        self,
        server_id: UUID,
        reason: str,
        correlation_id: UUID,
        causation_id: UUID | None = None,
    ) -> None:
        """Mark scenario stale due to an upstream catalog change."""
        self.is_stale = True
        self.stale_reason = reason
        self.version_number += 1
        self.updated_at = _utc_now()
        self.events.append(
            ScenarioInvalidatedByCatalogChange(
                correlation_id=correlation_id,
                causation_id=causation_id,
                aggregate_type="DecisionScenario",
                aggregate_id=self.id,
                owner_id=self.owner_id,
                scenario_id=self.id,
                server_id=server_id,
                reason=reason,
            )
        )

    def collect_new_events(self) -> list[DomainEvent]:
        """Drain and return pending domain events."""
        drained = list(self.events)
        self.events.clear()
        return drained


@dataclass(slots=True)
class User:
    """Aggregate root representing an authenticated platform user."""

    id: UUID
    email: str
    password_hash: str
    full_name: str
    role: UserRole = UserRole.ANALYST
    default_normalization: NormalizationMethod = NormalizationMethod.PAYOFF_TABLE
    default_mode: OptimizationMode = OptimizationMode.CLUSTER_SYNTHESIS
    created_at: datetime = field(default_factory=_utc_now)
    events: list[DomainEvent] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        self.email = _require_non_empty(self.email, "email").lower()
        self.full_name = _require_non_empty(self.full_name, "full_name")

    def update_profile(self, update: UserProfileUpdate, correlation_id: UUID) -> None:
        """Update display name and default solver settings without touching role."""
        self.full_name = _require_non_empty(update.full_name, "full_name")
        self.default_normalization = update.default_normalization
        self.default_mode = update.default_mode
        self.events.append(
            UserProfileUpdated(
                correlation_id=correlation_id,
                aggregate_type="User",
                aggregate_id=self.id,
                owner_id=self.id,
                user_id=self.id,
            )
        )

    def collect_new_events(self) -> list[DomainEvent]:
        """Drain and return pending domain events."""
        drained = list(self.events)
        self.events.clear()
        return drained
