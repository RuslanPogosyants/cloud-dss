"""Domain events and outbox envelope definitions."""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from uuid import UUID
from uuid import uuid4

from cloud_dss.domain.value_objects import ParetoDelta


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _empty_pareto_delta() -> ParetoDelta:
    return ParetoDelta(
        phase1_lambda=0.0,
        phase2_lambda=0.0,
        phase1_weighted_sum=0.0,
        phase2_weighted_sum=0.0,
        improved_criteria={},
    )


@dataclass(frozen=True, slots=True)
class DomainEvent:
    """Base immutable domain event carrying tracing metadata."""

    correlation_id: UUID
    aggregate_type: str
    aggregate_id: UUID
    owner_id: UUID | None = None
    causation_id: UUID | None = None
    event_id: UUID = field(default_factory=uuid4)
    occurred_at: datetime = field(default_factory=_utc_now)

    @property
    def event_type(self) -> str:
        """Return canonical class name used as event discriminator."""
        return type(self).__name__

    def to_payload(self) -> dict[str, object]:
        """Serialize domain-specific event fields to JSON-safe dict."""
        return {}


@dataclass(frozen=True, slots=True)
class ServerConfigurationChanged(DomainEvent):
    """Emitted when an admin updates a cloud server configuration."""

    server_id: UUID = field(default_factory=uuid4)
    new_version_number: int = 1

    def to_payload(self) -> dict[str, object]:
        return {
            "server_id": str(self.server_id),
            "new_version_number": self.new_version_number,
        }


@dataclass(frozen=True, slots=True)
class ServerConfigurationArchived(DomainEvent):
    """Emitted when an admin archives (soft-deletes) a server configuration."""

    server_id: UUID = field(default_factory=uuid4)
    new_version_number: int = 1

    def to_payload(self) -> dict[str, object]:
        return {
            "server_id": str(self.server_id),
            "new_version_number": self.new_version_number,
        }


@dataclass(frozen=True, slots=True)
class ScenarioConfigurationUpdated(DomainEvent):
    """Emitted when a scenario's goals, constraints, or settings are modified."""

    scenario_id: UUID = field(default_factory=uuid4)

    def to_payload(self) -> dict[str, object]:
        return {
            "scenario_id": str(self.scenario_id),
            "owner_id": str(self.owner_id) if self.owner_id is not None else None,
        }


@dataclass(frozen=True, slots=True)
class OptimizationCompleted(DomainEvent):
    """Emitted when an optimization run completes with a feasible solution."""

    run_id: UUID = field(default_factory=uuid4)
    scenario_id: UUID = field(default_factory=uuid4)
    lambda_value: float = 0.0

    def to_payload(self) -> dict[str, object]:
        return {
            "run_id": str(self.run_id),
            "scenario_id": str(self.scenario_id),
            "owner_id": str(self.owner_id) if self.owner_id is not None else None,
            "lambda_value": self.lambda_value,
        }


@dataclass(frozen=True, slots=True)
class ParetoDominanceRestored(DomainEvent):
    """Emitted when 3-phase Pareto restoration strictly improves Phase 1 solution."""

    run_id: UUID = field(default_factory=uuid4)
    scenario_id: UUID = field(default_factory=uuid4)
    pareto_delta: ParetoDelta = field(default_factory=_empty_pareto_delta)

    def to_payload(self) -> dict[str, object]:
        improved = {k.value: [v[0], v[1]] for k, v in self.pareto_delta.improved_criteria.items()}
        return {
            "run_id": str(self.run_id),
            "scenario_id": str(self.scenario_id),
            "owner_id": str(self.owner_id) if self.owner_id is not None else None,
            "pareto_delta": {
                "phase1_lambda": self.pareto_delta.phase1_lambda,
                "phase2_lambda": self.pareto_delta.phase2_lambda,
                "phase1_weighted_sum": self.pareto_delta.phase1_weighted_sum,
                "phase2_weighted_sum": self.pareto_delta.phase2_weighted_sum,
                "improved_criteria": improved,
            },
        }


@dataclass(frozen=True, slots=True)
class ScenarioInfeasibleDetected(DomainEvent):
    """Emitted when an optimization run is infeasible and needs elastic relaxation."""

    run_id: UUID = field(default_factory=uuid4)
    scenario_id: UUID = field(default_factory=uuid4)

    def to_payload(self) -> dict[str, object]:
        return {
            "run_id": str(self.run_id),
            "scenario_id": str(self.scenario_id),
            "owner_id": str(self.owner_id) if self.owner_id is not None else None,
        }


@dataclass(frozen=True, slots=True)
class ScenarioInvalidatedByCatalogChange(DomainEvent):
    """Emitted by the worker when a catalog change marks a scenario stale."""

    scenario_id: UUID = field(default_factory=uuid4)
    server_id: UUID = field(default_factory=uuid4)
    reason: str = ""

    def to_payload(self) -> dict[str, object]:
        return {
            "scenario_id": str(self.scenario_id),
            "owner_id": str(self.owner_id) if self.owner_id is not None else None,
            "server_id": str(self.server_id),
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class UserProfileUpdated(DomainEvent):
    """Audit event emitted on user profile update (never contains credentials)."""

    user_id: UUID = field(default_factory=uuid4)

    def to_payload(self) -> dict[str, object]:
        return {
            "user_id": str(self.user_id),
        }


@dataclass(frozen=True, slots=True)
class OutboxEnvelope:
    """Serialized event record ready for Redis Streams publication."""

    seq_id: int
    event_id: UUID
    event_type: str
    aggregate_type: str
    aggregate_id: UUID
    owner_id: UUID | None
    correlation_id: UUID
    causation_id: UUID | None
    payload: dict[str, object]
    occurred_at: datetime
