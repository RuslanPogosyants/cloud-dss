"""Abstract repositories and Unit of Work with single-point Outbox event drainage."""

from __future__ import annotations

import abc
from types import TracebackType
from uuid import UUID

from cloud_dss.domain.events import DomainEvent
from cloud_dss.domain.model import DecisionScenario
from cloud_dss.domain.model import OptimizationRun
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.model import User


class AbstractServerRepository(abc.ABC):
    """Repository contract for ServerConfiguration aggregates."""

    def __init__(self) -> None:
        self._seen: dict[UUID, ServerConfiguration] = {}

    def track(self, server: ServerConfiguration) -> None:
        self._seen[server.id] = server

    def iter_seen(self) -> list[ServerConfiguration]:
        return list(self._seen.values())

    def clear_seen(self) -> None:
        self._seen.clear()

    @abc.abstractmethod
    async def add(self, server: ServerConfiguration) -> None: ...

    @abc.abstractmethod
    async def get(self, server_id: UUID) -> ServerConfiguration | None: ...

    @abc.abstractmethod
    async def save(self, server: ServerConfiguration, expected_version: int) -> None: ...

    @abc.abstractmethod
    async def list_active(self) -> list[ServerConfiguration]: ...


class AbstractScenarioRepository(abc.ABC):
    """Repository contract for DecisionScenario aggregates."""

    def __init__(self) -> None:
        self._seen: dict[UUID, DecisionScenario] = {}

    def track(self, scenario: DecisionScenario) -> None:
        self._seen[scenario.id] = scenario

    def iter_seen(self) -> list[DecisionScenario]:
        return list(self._seen.values())

    def clear_seen(self) -> None:
        self._seen.clear()

    @abc.abstractmethod
    async def add(self, scenario: DecisionScenario) -> None: ...

    @abc.abstractmethod
    async def get(self, scenario_id: UUID) -> DecisionScenario | None: ...

    @abc.abstractmethod
    async def save(self, scenario: DecisionScenario, expected_version: int) -> None: ...

    @abc.abstractmethod
    async def delete(self, scenario_id: UUID) -> None: ...

    @abc.abstractmethod
    async def list_by_owner(self, owner_id: UUID) -> list[DecisionScenario]: ...


class AbstractUserRepository(abc.ABC):
    """Repository contract for User aggregates."""

    def __init__(self) -> None:
        self._seen: dict[UUID, User] = {}

    def track(self, user: User) -> None:
        self._seen[user.id] = user

    def iter_seen(self) -> list[User]:
        return list(self._seen.values())

    def clear_seen(self) -> None:
        self._seen.clear()

    @abc.abstractmethod
    async def add(self, user: User) -> None: ...

    @abc.abstractmethod
    async def get(self, user_id: UUID) -> User | None: ...

    @abc.abstractmethod
    async def get_by_email(self, email: str) -> User | None: ...

    @abc.abstractmethod
    async def save(self, user: User) -> None: ...


class AbstractOptimizationRunRepository(abc.ABC):
    """Repository contract for immutable OptimizationRun entities."""

    @abc.abstractmethod
    async def add(self, run: OptimizationRun) -> None: ...

    @abc.abstractmethod
    async def get(self, run_id: UUID) -> OptimizationRun | None: ...


class AbstractUnitOfWork(abc.ABC):
    """Transactional boundary draining aggregate events to outbox_events on commit."""

    servers: AbstractServerRepository
    scenarios: AbstractScenarioRepository
    users: AbstractUserRepository
    runs: AbstractOptimizationRunRepository

    async def __aenter__(self) -> AbstractUnitOfWork:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.rollback()

    async def commit(self) -> None:
        """Drain all pending aggregate domain events into outbox and commit transaction."""
        events = self._collect_all_new_events()
        if events:
            await self._save_outbox_events(events)
        await self._commit()

    def _collect_all_new_events(self) -> list[DomainEvent]:
        events: list[DomainEvent] = []
        for server in self.servers.iter_seen():
            events.extend(server.collect_new_events())
        for scenario in self.scenarios.iter_seen():
            events.extend(scenario.collect_new_events())
        for user in self.users.iter_seen():
            events.extend(user.collect_new_events())
        return events

    @abc.abstractmethod
    async def _save_outbox_events(self, events: list[DomainEvent]) -> None: ...

    @abc.abstractmethod
    async def _commit(self) -> None: ...

    @abc.abstractmethod
    async def rollback(self) -> None: ...

    @abc.abstractmethod
    async def create_pending_analytics(self, run_id: UUID) -> None: ...

    @abc.abstractmethod
    async def update_analytics_result(
        self,
        run_id: UUID,
        romero_frontier: list[dict[str, object]],
        weight_sensitivity: dict[str, object],
        method_benchmark: list[dict[str, object]],
    ) -> None: ...

    @abc.abstractmethod
    async def update_pareto_delta(self, run_id: UUID, pareto_delta: dict[str, object]) -> None: ...

    @abc.abstractmethod
    async def update_infeasibility_report(self, run_id: UUID, report: dict[str, object]) -> None: ...

    @abc.abstractmethod
    async def mark_analytics_failed(self, run_id: UUID, error_text: str) -> None: ...

    @abc.abstractmethod
    async def try_mark_event_processed(self, event_id: UUID, consumer_group: str) -> bool: ...

    @abc.abstractmethod
    async def find_stale_scenario_ids_for_server(self, server_id: UUID, new_version: int) -> list[UUID]: ...
