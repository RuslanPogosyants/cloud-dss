"""Explicit SQLAlchemy Core Data Mapper repositories with optimistic locking."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy import insert
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from cloud_dss.adapters.orm import decision_scenarios_table
from cloud_dss.adapters.orm import optimization_run_servers_table
from cloud_dss.adapters.orm import optimization_runs_table
from cloud_dss.adapters.orm import server_configurations_table
from cloud_dss.adapters.orm import users_table
from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import OptimizationStatus
from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.exceptions import ConcurrencyError
from cloud_dss.domain.model import DecisionScenario
from cloud_dss.domain.model import OptimizationRun
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.model import User
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.service_layer.serialization import as_dict
from cloud_dss.service_layer.serialization import as_float
from cloud_dss.service_layer.serialization import as_list
from cloud_dss.service_layer.serialization import as_str
from cloud_dss.service_layer.serialization import deserialize_deviations
from cloud_dss.service_layer.serialization import deserialize_goals
from cloud_dss.service_layer.serialization import deserialize_hard_constraints
from cloud_dss.service_layer.serialization import deserialize_payoff_table
from cloud_dss.service_layer.serialization import deserialize_ranking
from cloud_dss.service_layer.serialization import deserialize_selected_nodes
from cloud_dss.service_layer.serialization import deserialize_settings
from cloud_dss.service_layer.serialization import serialize_deviations
from cloud_dss.service_layer.serialization import serialize_goals
from cloud_dss.service_layer.serialization import serialize_hard_constraints
from cloud_dss.service_layer.serialization import serialize_payoff_table
from cloud_dss.service_layer.serialization import serialize_ranking
from cloud_dss.service_layer.serialization import serialize_selected_nodes
from cloud_dss.service_layer.serialization import serialize_settings
from cloud_dss.service_layer.unit_of_work import AbstractOptimizationRunRepository
from cloud_dss.service_layer.unit_of_work import AbstractScenarioRepository
from cloud_dss.service_layer.unit_of_work import AbstractServerRepository
from cloud_dss.service_layer.unit_of_work import AbstractUserRepository


def _row_to_server(row: RowMapping) -> ServerConfiguration:
    return ServerConfiguration(
        id=row["id"],
        provider=str(row["provider"]),
        name=str(row["name"]),
        region=str(row["region"]),
        is_fz152_compliant=bool(row["is_fz152_compliant"]),
        specs=CriteriaVector(
            monthly_cost_rub=float(row["monthly_cost_rub"]),
            vcpu=int(row["vcpu"]),
            ram_gb=int(row["ram_gb"]),
            nvme_gb=int(row["nvme_gb"]),
            sla_percent=float(row["sla_percent"]),
            latency_ms=float(row["latency_ms"]),
            network_gbps=float(row["network_gbps"]),
            security_score=int(row["security_score"]),
        ),
        is_active=bool(row["is_active"]),
        version_number=int(row["version_number"]),
        updated_at=row["updated_at"],
    )


def _row_to_scenario(row: RowMapping) -> DecisionScenario:
    return DecisionScenario(
        id=row["id"],
        owner_id=row["owner_id"],
        title=str(row["title"]),
        description=str(row["description"]),
        goals=deserialize_goals(row["goals_json"]),
        hard_constraints=deserialize_hard_constraints(row["hard_constraints_json"]),
        settings=deserialize_settings(row["settings_json"]),
        is_stale=bool(row["is_stale"]),
        stale_reason=str(row["stale_reason"]) if row["stale_reason"] is not None else None,
        latest_run_id=row["latest_run_id"],
        version_number=int(row["version_number"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_user(row: RowMapping) -> User:
    return User(
        id=row["id"],
        email=str(row["email"]),
        password_hash=str(row["password_hash"]),
        full_name=str(row["full_name"]),
        role=UserRole(str(row["role"])),
        default_normalization=NormalizationMethod(str(row["default_normalization"])),
        default_mode=OptimizationMode(str(row["default_mode"])),
        created_at=row["created_at"],
    )


def _row_to_run(row: RowMapping) -> OptimizationRun:
    achieved_raw = as_dict(row["achieved_criteria_json"], "achieved_criteria_json")
    achieved = {CriterionKey(k): as_float(v, k) for k, v in achieved_raw.items()}
    payoff_raw = row["payoff_table_json"]
    warnings_raw = as_list(row["warnings_json"], "warnings_json")
    created_at: datetime = row["created_at"]
    return OptimizationRun(
        id=row["id"],
        scenario_id=row["scenario_id"],
        owner_id=row["owner_id"],
        status=OptimizationStatus(str(row["status"])),
        mode=OptimizationMode(str(row["mode"])),
        normalization=NormalizationMethod(str(row["normalization"])),
        alpha=float(row["alpha"]),
        lambda_value=float(row["lambda_value"]) if row["lambda_value"] is not None else None,
        lp_relaxation_lambda=float(row["lp_relaxation_lambda"]) if row["lp_relaxation_lambda"] is not None else None,
        integrality_gap=float(row["integrality_gap"]) if row["integrality_gap"] is not None else None,
        is_pareto_restored=bool(row["is_pareto_restored"]),
        pareto_delta=None,
        input_snapshot=as_dict(row["input_snapshot_json"], "input_snapshot_json"),
        selected_nodes=deserialize_selected_nodes(row["selected_nodes_json"]),
        achieved_criteria=achieved,
        deviations=deserialize_deviations(row["deviations_json"]),
        ranking=deserialize_ranking(row["ranking_json"]),
        payoff_table=deserialize_payoff_table(payoff_raw) if payoff_raw is not None else None,
        warnings=tuple(as_str(w, "warnings") for w in warnings_raw),
        solve_time_ms=float(row["solve_time_ms"]),
        correlation_id=row["correlation_id"],
        created_at=created_at,
    )


class SqlAlchemyServerRepository(AbstractServerRepository):
    """Data Mapper repository for ServerConfiguration."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__()
        self._session = session

    async def add(self, server: ServerConfiguration) -> None:
        stmt = insert(server_configurations_table).values(
            id=server.id,
            provider=server.provider,
            name=server.name,
            region=server.region,
            is_fz152_compliant=server.is_fz152_compliant,
            monthly_cost_rub=server.specs.monthly_cost_rub,
            vcpu=server.specs.vcpu,
            ram_gb=server.specs.ram_gb,
            nvme_gb=server.specs.nvme_gb,
            sla_percent=server.specs.sla_percent,
            latency_ms=server.specs.latency_ms,
            network_gbps=server.specs.network_gbps,
            security_score=server.specs.security_score,
            is_active=server.is_active,
            version_number=server.version_number,
            updated_at=server.updated_at,
        )
        await self._session.execute(stmt)
        self.track(server)

    async def get(self, server_id: UUID) -> ServerConfiguration | None:
        stmt = select(server_configurations_table).where(server_configurations_table.c.id == server_id)
        row = (await self._session.execute(stmt)).mappings().first()
        if row is None:
            return None
        server = _row_to_server(row)
        self.track(server)
        return server

    async def save(self, server: ServerConfiguration, expected_version: int) -> None:
        stmt = (
            update(server_configurations_table)
            .where(server_configurations_table.c.id == server.id)
            .where(server_configurations_table.c.version_number == expected_version)
            .values(
                provider=server.provider,
                name=server.name,
                region=server.region,
                is_fz152_compliant=server.is_fz152_compliant,
                monthly_cost_rub=server.specs.monthly_cost_rub,
                vcpu=server.specs.vcpu,
                ram_gb=server.specs.ram_gb,
                nvme_gb=server.specs.nvme_gb,
                sla_percent=server.specs.sla_percent,
                latency_ms=server.specs.latency_ms,
                network_gbps=server.specs.network_gbps,
                security_score=server.specs.security_score,
                is_active=server.is_active,
                version_number=server.version_number,
                updated_at=server.updated_at,
            )
        )
        result: Any = await self._session.execute(stmt)
        if int(result.rowcount or 0) == 0:
            raise ConcurrencyError(f"ServerConfiguration {server.id} was modified concurrently")
        self.track(server)

    async def list_active(self) -> list[ServerConfiguration]:
        stmt = (
            select(server_configurations_table)
            .where(server_configurations_table.c.is_active.is_(True))
            .order_by(server_configurations_table.c.provider, server_configurations_table.c.monthly_cost_rub)
        )
        rows = (await self._session.execute(stmt)).mappings().all()
        return [_row_to_server(r) for r in rows]


class SqlAlchemyScenarioRepository(AbstractScenarioRepository):
    """Data Mapper repository for DecisionScenario."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__()
        self._session = session

    async def add(self, scenario: DecisionScenario) -> None:
        stmt = insert(decision_scenarios_table).values(
            id=scenario.id,
            owner_id=scenario.owner_id,
            title=scenario.title,
            description=scenario.description,
            goals_json=serialize_goals(scenario.goals),
            hard_constraints_json=serialize_hard_constraints(scenario.hard_constraints),
            settings_json=serialize_settings(scenario.settings),
            is_stale=scenario.is_stale,
            stale_reason=scenario.stale_reason,
            latest_run_id=scenario.latest_run_id,
            version_number=scenario.version_number,
            created_at=scenario.created_at,
            updated_at=scenario.updated_at,
        )
        await self._session.execute(stmt)
        self.track(scenario)

    async def get(self, scenario_id: UUID) -> DecisionScenario | None:
        stmt = select(decision_scenarios_table).where(decision_scenarios_table.c.id == scenario_id)
        row = (await self._session.execute(stmt)).mappings().first()
        if row is None:
            return None
        scenario = _row_to_scenario(row)
        self.track(scenario)
        return scenario

    async def save(self, scenario: DecisionScenario, expected_version: int) -> None:
        stmt = (
            update(decision_scenarios_table)
            .where(decision_scenarios_table.c.id == scenario.id)
            .where(decision_scenarios_table.c.version_number == expected_version)
            .values(
                title=scenario.title,
                description=scenario.description,
                goals_json=serialize_goals(scenario.goals),
                hard_constraints_json=serialize_hard_constraints(scenario.hard_constraints),
                settings_json=serialize_settings(scenario.settings),
                is_stale=scenario.is_stale,
                stale_reason=scenario.stale_reason,
                latest_run_id=scenario.latest_run_id,
                version_number=scenario.version_number,
                updated_at=scenario.updated_at,
            )
        )
        result: Any = await self._session.execute(stmt)
        if int(result.rowcount or 0) == 0:
            raise ConcurrencyError(f"DecisionScenario {scenario.id} was modified concurrently")
        self.track(scenario)

    async def delete(self, scenario_id: UUID) -> None:
        stmt = delete(decision_scenarios_table).where(decision_scenarios_table.c.id == scenario_id)
        await self._session.execute(stmt)

    async def list_by_owner(self, owner_id: UUID) -> list[DecisionScenario]:
        stmt = (
            select(decision_scenarios_table)
            .where(decision_scenarios_table.c.owner_id == owner_id)
            .order_by(decision_scenarios_table.c.updated_at.desc())
        )
        rows = (await self._session.execute(stmt)).mappings().all()
        return [_row_to_scenario(r) for r in rows]


class SqlAlchemyUserRepository(AbstractUserRepository):
    """Data Mapper repository for User."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__()
        self._session = session

    async def add(self, user: User) -> None:
        stmt = insert(users_table).values(
            id=user.id,
            email=user.email,
            password_hash=user.password_hash,
            full_name=user.full_name,
            role=user.role.value,
            default_normalization=user.default_normalization.value,
            default_mode=user.default_mode.value,
            created_at=user.created_at,
        )
        await self._session.execute(stmt)
        self.track(user)

    async def get(self, user_id: UUID) -> User | None:
        stmt = select(users_table).where(users_table.c.id == user_id)
        row = (await self._session.execute(stmt)).mappings().first()
        if row is None:
            return None
        user = _row_to_user(row)
        self.track(user)
        return user

    async def get_by_email(self, email: str) -> User | None:
        stmt = select(users_table).where(users_table.c.email == email.strip().lower())
        row = (await self._session.execute(stmt)).mappings().first()
        if row is None:
            return None
        user = _row_to_user(row)
        self.track(user)
        return user

    async def save(self, user: User) -> None:
        stmt = (
            update(users_table)
            .where(users_table.c.id == user.id)
            .values(
                full_name=user.full_name,
                default_normalization=user.default_normalization.value,
                default_mode=user.default_mode.value,
            )
        )
        await self._session.execute(stmt)
        self.track(user)


class SqlAlchemyOptimizationRunRepository(AbstractOptimizationRunRepository):
    """Data Mapper repository for OptimizationRun + optimization_run_servers links."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, run: OptimizationRun) -> None:
        stmt = insert(optimization_runs_table).values(
            id=run.id,
            scenario_id=run.scenario_id,
            owner_id=run.owner_id,
            status=run.status.value,
            mode=run.mode.value,
            normalization=run.normalization.value,
            alpha=run.alpha,
            lambda_value=run.lambda_value,
            lp_relaxation_lambda=run.lp_relaxation_lambda,
            integrality_gap=run.integrality_gap,
            is_pareto_restored=run.is_pareto_restored,
            input_snapshot_json=run.input_snapshot,
            selected_nodes_json=serialize_selected_nodes(run.selected_nodes),
            achieved_criteria_json={k.value: v for k, v in run.achieved_criteria.items()},
            deviations_json=serialize_deviations(run.deviations),
            ranking_json=serialize_ranking(run.ranking),
            payoff_table_json=serialize_payoff_table(run.payoff_table) if run.payoff_table is not None else None,
            warnings_json=list(run.warnings),
            solve_time_ms=run.solve_time_ms,
            correlation_id=run.correlation_id,
            created_at=run.created_at,
        )
        await self._session.execute(stmt)
        if run.selected_nodes:
            link_rows = [
                {
                    "run_id": run.id,
                    "server_id": node.server_id,
                    "server_version": node.server_version,
                    "node_count": node.count,
                }
                for node in run.selected_nodes
            ]
            await self._session.execute(insert(optimization_run_servers_table), link_rows)

    async def get(self, run_id: UUID) -> OptimizationRun | None:
        stmt = select(optimization_runs_table).where(optimization_runs_table.c.id == run_id)
        row = (await self._session.execute(stmt)).mappings().first()
        if row is None:
            return None
        return _row_to_run(row)
