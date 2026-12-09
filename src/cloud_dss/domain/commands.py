"""Domain commands handled by the API Command Bus."""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from uuid import UUID
from uuid import uuid4

from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings


def _default_specs() -> CriteriaVector:
    return CriteriaVector(1000.0, 1, 1, 10, 99.9, 10.0, 1.0, 5)


@dataclass(frozen=True, slots=True)
class Command:
    """Base immutable command with request correlation ID."""

    correlation_id: UUID = field(default_factory=uuid4)


@dataclass(frozen=True, slots=True)
class CreateScenarioCommand(Command):
    """Create a new decision scenario owned by the current user."""

    owner_id: UUID = field(default_factory=uuid4)
    title: str = ""
    description: str = ""
    goals: tuple[GoalSpec, ...] = ()
    hard_constraints: HardConstraints = field(default_factory=HardConstraints)
    settings: OptimizationSettings = field(default_factory=OptimizationSettings)


@dataclass(frozen=True, slots=True)
class UpdateScenarioCommand(Command):
    """Modify an existing decision scenario (marks it stale)."""

    scenario_id: UUID = field(default_factory=uuid4)
    actor_id: UUID = field(default_factory=uuid4)
    actor_role: UserRole = UserRole.ANALYST
    title: str = ""
    description: str = ""
    goals: tuple[GoalSpec, ...] = ()
    hard_constraints: HardConstraints = field(default_factory=HardConstraints)
    settings: OptimizationSettings = field(default_factory=OptimizationSettings)


@dataclass(frozen=True, slots=True)
class DeleteScenarioCommand(Command):
    """Delete an existing decision scenario owned by the actor (or admin)."""

    scenario_id: UUID = field(default_factory=uuid4)
    actor_id: UUID = field(default_factory=uuid4)
    actor_role: UserRole = UserRole.ANALYST


@dataclass(frozen=True, slots=True)
class RunOptimizationCommand(Command):
    """Execute Chebyshev / Extended GP optimization for a scenario."""

    scenario_id: UUID = field(default_factory=uuid4)
    actor_id: UUID = field(default_factory=uuid4)
    actor_role: UserRole = UserRole.ANALYST


@dataclass(frozen=True, slots=True)
class CreateServerCommand(Command):
    """Add a new server configuration to the catalog (admin only)."""

    provider: str = ""
    name: str = ""
    region: str = ""
    is_fz152_compliant: bool = False
    specs: CriteriaVector = field(default_factory=_default_specs)


@dataclass(frozen=True, slots=True)
class UpdateServerCommand(Command):
    """Update an existing server configuration (admin only)."""

    server_id: UUID = field(default_factory=uuid4)
    provider: str = ""
    name: str = ""
    region: str = ""
    is_fz152_compliant: bool = False
    specs: CriteriaVector = field(default_factory=_default_specs)


@dataclass(frozen=True, slots=True)
class ArchiveServerCommand(Command):
    """Soft-delete (archive) a server configuration (admin only)."""

    server_id: UUID = field(default_factory=uuid4)


@dataclass(frozen=True, slots=True)
class RegisterUserCommand(Command):
    """Register a new analyst user account."""

    email: str = ""
    plain_password: str = ""
    full_name: str = ""


@dataclass(frozen=True, slots=True)
class UpdateProfileCommand(Command):
    """Update authenticated user's profile and default solver preferences."""

    user_id: UUID = field(default_factory=uuid4)
    full_name: str = ""
    default_normalization: NormalizationMethod = NormalizationMethod.PAYOFF_TABLE
    default_mode: OptimizationMode = OptimizationMode.CLUSTER_SYNTHESIS
