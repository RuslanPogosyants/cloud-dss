"""In-memory test doubles for pure unit testing of service_layer."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from uuid import UUID

from cloud_dss.domain.enums import AnalyticsStatus
from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import OptimizationStatus
from cloud_dss.domain.events import DomainEvent
from cloud_dss.domain.events import OutboxEnvelope
from cloud_dss.domain.model import DecisionScenario
from cloud_dss.domain.model import OptimizationRun
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.model import User
from cloud_dss.domain.ports import LinearGPOutcome
from cloud_dss.domain.ports import LinearGPProblem
from cloud_dss.domain.ports import OptimizationOutcome
from cloud_dss.domain.ports import OptimizationProblem
from cloud_dss.domain.value_objects import CacheStats
from cloud_dss.domain.value_objects import InfeasibilityReport
from cloud_dss.domain.value_objects import ParetoDelta
from cloud_dss.domain.value_objects import PayoffTable
from cloud_dss.domain.value_objects import SelectedNode
from cloud_dss.service_layer.unit_of_work import AbstractOptimizationRunRepository
from cloud_dss.service_layer.unit_of_work import AbstractScenarioRepository
from cloud_dss.service_layer.unit_of_work import AbstractServerRepository
from cloud_dss.service_layer.unit_of_work import AbstractUnitOfWork
from cloud_dss.service_layer.unit_of_work import AbstractUserRepository


class FakeServerRepository(AbstractServerRepository):
    def __init__(self, items: dict[UUID, ServerConfiguration]) -> None:
        super().__init__()
        self._items = items

    async def add(self, server: ServerConfiguration) -> None:
        self._items[server.id] = server
        self.track(server)

    async def get(self, server_id: UUID) -> ServerConfiguration | None:
        srv = self._items.get(server_id)
        if srv is not None:
            self.track(srv)
        return srv

    async def save(self, server: ServerConfiguration, expected_version: int) -> None:
        self._items[server.id] = server
        self.track(server)

    async def list_active(self) -> list[ServerConfiguration]:
        return [s for s in self._items.values() if s.is_active]


class FakeScenarioRepository(AbstractScenarioRepository):
    def __init__(self, items: dict[UUID, DecisionScenario]) -> None:
        super().__init__()
        self._items = items

    async def add(self, scenario: DecisionScenario) -> None:
        self._items[scenario.id] = scenario
        self.track(scenario)

    async def get(self, scenario_id: UUID) -> DecisionScenario | None:
        sc = self._items.get(scenario_id)
        if sc is not None:
            self.track(sc)
        return sc

    async def save(self, scenario: DecisionScenario, expected_version: int) -> None:
        self._items[scenario.id] = scenario
        self.track(scenario)

    async def delete(self, scenario_id: UUID) -> None:
        self._items.pop(scenario_id, None)

    async def list_by_owner(self, owner_id: UUID) -> list[DecisionScenario]:
        return [s for s in self._items.values() if s.owner_id == owner_id]


class FakeUserRepository(AbstractUserRepository):
    def __init__(self, items: dict[UUID, User]) -> None:
        super().__init__()
        self._items = items

    async def add(self, user: User) -> None:
        self._items[user.id] = user
        self.track(user)

    async def get(self, user_id: UUID) -> User | None:
        u = self._items.get(user_id)
        if u is not None:
            self.track(u)
        return u

    async def get_by_email(self, email: str) -> User | None:
        norm = email.strip().lower()
        for user in self._items.values():
            if user.email == norm:
                self.track(user)
                return user
        return None

    async def save(self, user: User) -> None:
        self._items[user.id] = user
        self.track(user)


class FakeRunRepository(AbstractOptimizationRunRepository):
    def __init__(self, items: dict[UUID, OptimizationRun]) -> None:
        super().__init__()
        self._items = items

    async def add(self, run: OptimizationRun) -> None:
        self._items[run.id] = run

    async def get(self, run_id: UUID) -> OptimizationRun | None:
        return self._items.get(run_id)


class FakeUnitOfWork(AbstractUnitOfWork):
    """In-memory Unit of Work draining domain events to outbox_events on commit."""

    def __init__(self) -> None:
        self._servers_store: dict[UUID, ServerConfiguration] = {}
        self._scenarios_store: dict[UUID, DecisionScenario] = {}
        self._users_store: dict[UUID, User] = {}
        self._runs_store: dict[UUID, OptimizationRun] = {}
        self.servers: AbstractServerRepository = FakeServerRepository(self._servers_store)
        self.scenarios: AbstractScenarioRepository = FakeScenarioRepository(self._scenarios_store)
        self.users: AbstractUserRepository = FakeUserRepository(self._users_store)
        self.runs: AbstractOptimizationRunRepository = FakeRunRepository(self._runs_store)
        self.outbox_events: list[DomainEvent] = []
        self.analytics_rows: dict[UUID, dict[str, object]] = {}
        self.processed_events: set[tuple[UUID, str]] = set()
        self.commit_count: int = 0
        self.rollback_count: int = 0

    async def __aenter__(self) -> FakeUnitOfWork:
        self.servers.clear_seen()
        self.scenarios.clear_seen()
        self.users.clear_seen()
        return self

    async def _save_outbox_events(self, events: list[DomainEvent]) -> None:
        self.outbox_events.extend(events)

    async def _commit(self) -> None:
        self.commit_count += 1

    async def rollback(self) -> None:
        self.rollback_count += 1

    async def create_pending_analytics(self, run_id: UUID) -> None:
        self.analytics_rows[run_id] = {"status": AnalyticsStatus.PENDING.value}

    async def update_analytics_result(
        self,
        run_id: UUID,
        romero_frontier: list[dict[str, object]],
        weight_sensitivity: dict[str, object],
        method_benchmark: list[dict[str, object]],
    ) -> None:
        row = self.analytics_rows.setdefault(run_id, {})
        row["status"] = AnalyticsStatus.READY.value
        row["romero_frontier"] = romero_frontier
        row["weight_sensitivity"] = weight_sensitivity
        row["method_benchmark"] = method_benchmark

    async def update_pareto_delta(self, run_id: UUID, pareto_delta: dict[str, object]) -> None:
        row = self.analytics_rows.setdefault(run_id, {})
        row["pareto_delta"] = pareto_delta

    async def update_infeasibility_report(self, run_id: UUID, report: dict[str, object]) -> None:
        row = self.analytics_rows.setdefault(run_id, {})
        row["status"] = AnalyticsStatus.READY.value
        row["infeasibility_suggestions"] = report

    async def mark_analytics_failed(self, run_id: UUID, error_text: str) -> None:
        row = self.analytics_rows.setdefault(run_id, {})
        row["status"] = AnalyticsStatus.FAILED.value
        row["error_text"] = error_text

    async def try_mark_event_processed(self, event_id: UUID, consumer_group: str) -> bool:
        key = (event_id, consumer_group)
        if key in self.processed_events:
            return False
        self.processed_events.add(key)
        return True

    async def find_stale_scenario_ids_for_server(self, server_id: UUID, new_version: int) -> list[UUID]:
        affected: list[UUID] = []
        for scenario in self._scenarios_store.values():
            if scenario.latest_run_id is None:
                continue
            run = self._runs_store.get(scenario.latest_run_id)
            if run is None:
                continue
            if any(n.server_id == server_id and n.server_version < new_version for n in run.selected_nodes):
                affected.append(scenario.id)
        return affected


class FakeCache:
    """In-memory cache double tracking hits, misses, and prefix deletions."""

    def __init__(self) -> None:
        self.store: dict[str, dict[str, object]] = {}
        self.hits = 0
        self.misses = 0
        self.deleted_prefixes: list[str] = []

    async def get_json(self, key: str) -> dict[str, object] | None:
        val = self.store.get(key)
        if val is None:
            self.misses += 1
            return None
        self.hits += 1
        return val

    async def set_json(self, key: str, value: dict[str, object], ttl_seconds: int) -> None:
        self.store[key] = value

    async def delete_by_prefix(self, prefix: str) -> int:
        self.deleted_prefixes.append(prefix)
        keys = [k for k in self.store if k.startswith(prefix)]
        for k in keys:
            del self.store[k]
        return len(keys)

    async def get_stats(self) -> CacheStats:
        total = self.hits + self.misses
        return CacheStats(
            hits=self.hits,
            misses=self.misses,
            hit_ratio=(self.hits / total) if total > 0 else 0.0,
            key_count=len(self.store),
        )


class FakeOptimizationEngine:
    """Deterministic solver double recording calls to solve() and compute_payoff_table()."""

    def __init__(
        self,
        *,
        status: OptimizationStatus = OptimizationStatus.OPTIMAL,
        is_pareto_restored: bool = False,
    ) -> None:
        self.status = status
        self.is_pareto_restored = is_pareto_restored
        self.solve_calls: list[OptimizationProblem] = []
        self.payoff_calls: list[OptimizationProblem] = []

    def compute_payoff_table(self, problem: OptimizationProblem) -> PayoffTable:
        self.payoff_calls.append(problem)
        ideal = dict.fromkeys(CriterionKey, 10.0)
        nadir = dict.fromkeys(CriterionKey, 100.0)
        return PayoffTable(ideal=ideal, nadir=nadir, matrix={k: dict(ideal) for k in CriterionKey})

    def solve(self, problem: OptimizationProblem) -> OptimizationOutcome:
        self.solve_calls.append(problem)
        if self.status == OptimizationStatus.INFEASIBLE or not problem.catalog:
            return OptimizationOutcome(
                status=OptimizationStatus.INFEASIBLE,
                selected_nodes=(),
                achieved_criteria={},
                deviations=(),
                lambda_value=None,
                weighted_sum_avg=None,
                lp_relaxation_lambda=None,
                integrality_gap=None,
                is_pareto_restored=False,
                pareto_delta=None,
                ranking=(),
                payoff_table=problem.payoff_table,
                warnings=(),
                solve_time_ms=1.0,
            )
        srv = problem.catalog[0]
        delta = (
            ParetoDelta(
                phase1_lambda=0.2,
                phase2_lambda=0.2,
                phase1_weighted_sum=0.5,
                phase2_weighted_sum=0.3,
                improved_criteria={CriterionKey.MONTHLY_COST_RUB: (50_000.0, 40_000.0)},
            )
            if self.is_pareto_restored
            else None
        )
        return OptimizationOutcome(
            status=OptimizationStatus.OPTIMAL,
            selected_nodes=(
                SelectedNode(
                    server_id=srv.id,
                    server_version=srv.version_number,
                    provider=srv.provider,
                    name=srv.name,
                    region=srv.region,
                    count=2,
                    unit_cost_rub=srv.specs.monthly_cost_rub,
                ),
            ),
            achieved_criteria=srv.specs.as_criteria_dict(),
            deviations=(),
            lambda_value=0.2,
            weighted_sum_avg=0.05,
            lp_relaxation_lambda=0.15,
            integrality_gap=0.25,
            is_pareto_restored=self.is_pareto_restored,
            pareto_delta=delta,
            ranking=(),
            payoff_table=problem.payoff_table,
            warnings=(),
            solve_time_ms=2.0,
        )

    def solve_linear_gp(self, linear_problem: LinearGPProblem) -> LinearGPOutcome:
        return LinearGPOutcome(OptimizationStatus.OPTIMAL, (), 0.0, 0.0, ())

    def compute_elastic_relaxation(self, problem: OptimizationProblem) -> InfeasibilityReport:
        return InfeasibilityReport(is_categorical_empty=False, summary="OK", suggestions=())

    def export_lp_model(self, problem: OptimizationProblem) -> str:
        return "Minimize\n obj: lam\nEnd\n"


class FakePasswordHasher:
    def hash_password(self, plain_password: str) -> str:
        return f"fakehash${plain_password}"

    def verify_password(self, plain_password: str, password_hash: str) -> bool:
        return password_hash == f"fakehash${plain_password}"


class FakeEventPublisher:
    def __init__(self) -> None:
        self.published: list[OutboxEnvelope] = []
        self.sse_messages: list[tuple[UUID, dict[str, object]]] = []

    async def publish(self, event: OutboxEnvelope) -> str:
        self.published.append(event)
        return f"1-{len(self.published)}"

    async def notify_sse(self, owner_id: UUID, payload: dict[str, object]) -> None:
        self.sse_messages.append((owner_id, payload))


def utc_now() -> datetime:
    return datetime.now(UTC)
