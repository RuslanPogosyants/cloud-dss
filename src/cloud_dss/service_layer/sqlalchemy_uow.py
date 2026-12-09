"""PostgreSQL Unit of Work implementing atomic Transactional Outbox persistence."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from types import TracebackType
from uuid import UUID

from sqlalchemy import insert
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.asyncio import async_sessionmaker

from cloud_dss.adapters.orm import decision_scenarios_table
from cloud_dss.adapters.orm import optimization_run_servers_table
from cloud_dss.adapters.orm import outbox_events_table
from cloud_dss.adapters.orm import processed_events_table
from cloud_dss.adapters.orm import run_analytics_views_table
from cloud_dss.adapters.repository import SqlAlchemyOptimizationRunRepository
from cloud_dss.adapters.repository import SqlAlchemyScenarioRepository
from cloud_dss.adapters.repository import SqlAlchemyServerRepository
from cloud_dss.adapters.repository import SqlAlchemyUserRepository
from cloud_dss.domain.enums import AnalyticsStatus
from cloud_dss.domain.events import DomainEvent
from cloud_dss.service_layer.unit_of_work import AbstractUnitOfWork


class SqlAlchemyUnitOfWork(AbstractUnitOfWork):
    """Async SQLAlchemy Unit of Work storing aggregates and outbox_events in one TX."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self._session: AsyncSession | None = None

    async def __aenter__(self) -> SqlAlchemyUnitOfWork:
        self._session = self._session_factory()
        self.servers = SqlAlchemyServerRepository(self._session)
        self.scenarios = SqlAlchemyScenarioRepository(self._session)
        self.users = SqlAlchemyUserRepository(self._session)
        self.runs = SqlAlchemyOptimizationRunRepository(self._session)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        try:
            await self.rollback()
        finally:
            if self._session is not None:
                await self._session.close()
                self._session = None

    def _require_session(self) -> AsyncSession:
        if self._session is None:
            raise RuntimeError("SqlAlchemyUnitOfWork must be entered via 'async with'")
        return self._session

    async def _save_outbox_events(self, events: list[DomainEvent]) -> None:
        session = self._require_session()
        rows = [
            {
                "event_id": ev.event_id,
                "event_type": ev.event_type,
                "aggregate_type": ev.aggregate_type,
                "aggregate_id": ev.aggregate_id,
                "owner_id": ev.owner_id,
                "correlation_id": ev.correlation_id,
                "causation_id": ev.causation_id,
                "payload_json": ev.to_payload(),
                "status": "pending",
                "created_at": ev.occurred_at,
                "published_at": None,
            }
            for ev in events
        ]
        await session.execute(insert(outbox_events_table), rows)

    async def _commit(self) -> None:
        await self._require_session().commit()

    async def rollback(self) -> None:
        if self._session is not None:
            await self._session.rollback()

    async def create_pending_analytics(self, run_id: UUID) -> None:
        session = self._require_session()
        stmt = insert(run_analytics_views_table).values(
            run_id=run_id,
            status=AnalyticsStatus.PENDING.value,
            updated_at=datetime.now(UTC),
        )
        await session.execute(stmt)

    async def update_analytics_result(
        self,
        run_id: UUID,
        romero_frontier: list[dict[str, object]],
        weight_sensitivity: dict[str, object],
        method_benchmark: list[dict[str, object]],
    ) -> None:
        session = self._require_session()
        stmt = (
            update(run_analytics_views_table)
            .where(run_analytics_views_table.c.run_id == run_id)
            .values(
                status=AnalyticsStatus.READY.value,
                romero_frontier_json=romero_frontier,
                weight_sensitivity_json=weight_sensitivity,
                method_benchmark_json=method_benchmark,
                error_text=None,
                updated_at=datetime.now(UTC),
            )
        )
        await session.execute(stmt)

    async def update_pareto_delta(self, run_id: UUID, pareto_delta: dict[str, object]) -> None:
        session = self._require_session()
        stmt = (
            update(run_analytics_views_table)
            .where(run_analytics_views_table.c.run_id == run_id)
            .values(
                pareto_delta_json=pareto_delta,
                updated_at=datetime.now(UTC),
            )
        )
        await session.execute(stmt)

    async def update_infeasibility_report(self, run_id: UUID, report: dict[str, object]) -> None:
        session = self._require_session()
        stmt = (
            update(run_analytics_views_table)
            .where(run_analytics_views_table.c.run_id == run_id)
            .values(
                status=AnalyticsStatus.READY.value,
                infeasibility_suggestions_json=report,
                error_text=None,
                updated_at=datetime.now(UTC),
            )
        )
        await session.execute(stmt)

    async def mark_analytics_failed(self, run_id: UUID, error_text: str) -> None:
        session = self._require_session()
        stmt = (
            update(run_analytics_views_table)
            .where(run_analytics_views_table.c.run_id == run_id)
            .values(
                status=AnalyticsStatus.FAILED.value,
                error_text=error_text,
                updated_at=datetime.now(UTC),
            )
        )
        await session.execute(stmt)

    async def try_mark_event_processed(self, event_id: UUID, consumer_group: str) -> bool:
        session = self._require_session()
        stmt = (
            pg_insert(processed_events_table)
            .values(
                event_id=event_id,
                consumer_group=consumer_group,
                processed_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing(index_elements=["event_id", "consumer_group"])
            .returning(processed_events_table.c.event_id)
        )
        row = (await session.execute(stmt)).first()
        return row is not None

    async def find_stale_scenario_ids_for_server(self, server_id: UUID, new_version: int) -> list[UUID]:
        session = self._require_session()
        stmt = (
            select(decision_scenarios_table.c.id)
            .join(
                optimization_run_servers_table,
                decision_scenarios_table.c.latest_run_id == optimization_run_servers_table.c.run_id,
            )
            .where(optimization_run_servers_table.c.server_id == server_id)
            .where(optimization_run_servers_table.c.server_version < new_version)
        )
        rows = (await session.execute(stmt)).scalars().all()
        return list(rows)
