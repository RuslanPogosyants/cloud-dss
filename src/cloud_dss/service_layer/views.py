"""CQRS read-side query views reading directly from SQLAlchemy Core tables."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncEngine

from cloud_dss.adapters.orm import decision_scenarios_table
from cloud_dss.adapters.orm import optimization_runs_table
from cloud_dss.adapters.orm import outbox_events_table
from cloud_dss.adapters.orm import run_analytics_views_table
from cloud_dss.adapters.orm import server_configurations_table
from cloud_dss.adapters.orm import users_table
from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.exceptions import AuthorizationError
from cloud_dss.domain.exceptions import NotFoundError
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.services.pareto import find_pareto_efficient_ids
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import sla_percent_to_downtime_min


@dataclass(frozen=True, slots=True)
class ServerCatalogFilter:
    """Query filters for the cloud server catalog view."""

    provider: str | None = None
    region: str | None = None
    is_fz152_only: bool = False
    is_include_inactive: bool = False
    is_only_pareto_efficient: bool = False


def _row_to_server_entity(row: RowMapping) -> ServerConfiguration:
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


def _server_row_to_dict(row: RowMapping, is_pareto_efficient: bool) -> dict[str, object]:
    sla_percent = float(row["sla_percent"])
    return {
        "id": str(row["id"]),
        "provider": str(row["provider"]),
        "name": str(row["name"]),
        "region": str(row["region"]),
        "is_fz152_compliant": bool(row["is_fz152_compliant"]),
        "monthly_cost_rub": float(row["monthly_cost_rub"]),
        "vcpu": int(row["vcpu"]),
        "ram_gb": int(row["ram_gb"]),
        "nvme_gb": int(row["nvme_gb"]),
        "sla_percent": sla_percent,
        "annual_downtime_min": round(sla_percent_to_downtime_min(sla_percent), 4),
        "latency_ms": float(row["latency_ms"]),
        "network_gbps": float(row["network_gbps"]),
        "security_score": int(row["security_score"]),
        "is_active": bool(row["is_active"]),
        "version_number": int(row["version_number"]),
        "is_pareto_efficient": is_pareto_efficient,
        "updated_at": row["updated_at"].isoformat(),
    }


async def list_servers_view(engine: AsyncEngine, flt: ServerCatalogFilter) -> list[dict[str, object]]:
    """List server configurations with optional filtering and Pareto-efficiency tagging."""
    stmt = select(server_configurations_table)
    if not flt.is_include_inactive:
        stmt = stmt.where(server_configurations_table.c.is_active.is_(True))
    if flt.provider:
        stmt = stmt.where(server_configurations_table.c.provider == flt.provider)
    if flt.region:
        stmt = stmt.where(server_configurations_table.c.region == flt.region)
    if flt.is_fz152_only:
        stmt = stmt.where(server_configurations_table.c.is_fz152_compliant.is_(True))
    stmt = stmt.order_by(server_configurations_table.c.provider, server_configurations_table.c.monthly_cost_rub)

    async with engine.connect() as conn:
        rows = (await conn.execute(stmt)).mappings().all()

    entities = [_row_to_server_entity(r) for r in rows]
    pareto_ids = find_pareto_efficient_ids(entities)
    result: list[dict[str, object]] = []
    for row in rows:
        is_eff = row["id"] in pareto_ids
        if flt.is_only_pareto_efficient and not is_eff:
            continue
        result.append(_server_row_to_dict(row, is_pareto_efficient=is_eff))
    return result


async def get_server_view(engine: AsyncEngine, server_id: UUID) -> dict[str, object]:
    """Fetch a single server configuration view."""
    stmt = select(server_configurations_table).where(server_configurations_table.c.id == server_id)
    async with engine.connect() as conn:
        row = (await conn.execute(stmt)).mappings().first()
    if row is None:
        raise NotFoundError("Сервер не найден")
    return _server_row_to_dict(row, is_pareto_efficient=True)


async def get_user_view(engine: AsyncEngine, user_id: UUID) -> dict[str, object] | None:
    """Return safe public user profile without password hash."""
    stmt = select(users_table).where(users_table.c.id == user_id)
    async with engine.connect() as conn:
        row = (await conn.execute(stmt)).mappings().first()
    if row is None:
        return None
    return {
        "id": str(row["id"]),
        "email": str(row["email"]),
        "full_name": str(row["full_name"]),
        "role": str(row["role"]),
        "default_normalization": str(row["default_normalization"]),
        "default_mode": str(row["default_mode"]),
        "created_at": row["created_at"].isoformat(),
    }


async def list_scenarios_view(engine: AsyncEngine, owner_id: UUID) -> list[dict[str, object]]:
    """List scenarios owned by the current user ordered by recent updates."""
    stmt = (
        select(decision_scenarios_table)
        .where(decision_scenarios_table.c.owner_id == owner_id)
        .order_by(decision_scenarios_table.c.updated_at.desc())
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(stmt)).mappings().all()
    return [
        {
            "id": str(r["id"]),
            "owner_id": str(r["owner_id"]),
            "title": str(r["title"]),
            "description": str(r["description"]),
            "goals": r["goals_json"],
            "hard_constraints": r["hard_constraints_json"],
            "settings": r["settings_json"],
            "is_stale": bool(r["is_stale"]),
            "stale_reason": r["stale_reason"],
            "latest_run_id": str(r["latest_run_id"]) if r["latest_run_id"] is not None else None,
            "version_number": int(r["version_number"]),
            "created_at": r["created_at"].isoformat(),
            "updated_at": r["updated_at"].isoformat(),
        }
        for r in rows
    ]


async def get_scenario_detail_view(
    engine: AsyncEngine,
    scenario_id: UUID,
    actor_id: UUID,
    actor_role: UserRole,
) -> dict[str, object]:
    """Fetch scenario details plus its run history with strict ownership check."""
    stmt = select(decision_scenarios_table).where(decision_scenarios_table.c.id == scenario_id)
    runs_stmt = (
        select(optimization_runs_table)
        .where(optimization_runs_table.c.scenario_id == scenario_id)
        .order_by(optimization_runs_table.c.created_at.desc())
        .limit(20)
    )
    async with engine.connect() as conn:
        row = (await conn.execute(stmt)).mappings().first()
        if row is None:
            raise NotFoundError("Сценарий не найден")
        if row["owner_id"] != actor_id and actor_role != UserRole.ADMIN:
            raise AuthorizationError("Нет доступа к чужому сценарию")
        run_rows = (await conn.execute(runs_stmt)).mappings().all()

    return {
        "id": str(row["id"]),
        "owner_id": str(row["owner_id"]),
        "title": str(row["title"]),
        "description": str(row["description"]),
        "goals": row["goals_json"],
        "hard_constraints": row["hard_constraints_json"],
        "settings": row["settings_json"],
        "is_stale": bool(row["is_stale"]),
        "stale_reason": row["stale_reason"],
        "latest_run_id": str(row["latest_run_id"]) if row["latest_run_id"] is not None else None,
        "version_number": int(row["version_number"]),
        "created_at": row["created_at"].isoformat(),
        "updated_at": row["updated_at"].isoformat(),
        "runs": [
            {
                "id": str(rr["id"]),
                "status": str(rr["status"]),
                "mode": str(rr["mode"]),
                "normalization": str(rr["normalization"]),
                "alpha": float(rr["alpha"]),
                "lambda_value": rr["lambda_value"],
                "is_pareto_restored": bool(rr["is_pareto_restored"]),
                "solve_time_ms": float(rr["solve_time_ms"]),
                "created_at": rr["created_at"].isoformat(),
            }
            for rr in run_rows
        ],
    }


async def get_run_detail_view(
    engine: AsyncEngine,
    run_id: UUID,
    actor_id: UUID,
    actor_role: UserRole,
) -> dict[str, object]:
    """Fetch complete optimization run with joined async analytics view and ownership check."""
    stmt = (
        select(
            optimization_runs_table,
            run_analytics_views_table.c.status.label("analytics_status"),
            run_analytics_views_table.c.romero_frontier_json,
            run_analytics_views_table.c.weight_sensitivity_json,
            run_analytics_views_table.c.method_benchmark_json,
            run_analytics_views_table.c.infeasibility_suggestions_json,
            run_analytics_views_table.c.pareto_delta_json,
            run_analytics_views_table.c.error_text,
        )
        .outerjoin(
            run_analytics_views_table,
            optimization_runs_table.c.id == run_analytics_views_table.c.run_id,
        )
        .where(optimization_runs_table.c.id == run_id)
    )
    async with engine.connect() as conn:
        row = (await conn.execute(stmt)).mappings().first()
    if row is None:
        raise NotFoundError("Расчёт не найден")
    if row["owner_id"] != actor_id and actor_role != UserRole.ADMIN:
        raise AuthorizationError("Нет доступа к чужому расчёту")

    return {
        "id": str(row["id"]),
        "scenario_id": str(row["scenario_id"]),
        "owner_id": str(row["owner_id"]),
        "status": str(row["status"]),
        "mode": str(row["mode"]),
        "normalization": str(row["normalization"]),
        "alpha": float(row["alpha"]),
        "lambda_value": row["lambda_value"],
        "lp_relaxation_lambda": row["lp_relaxation_lambda"],
        "integrality_gap": row["integrality_gap"],
        "is_pareto_restored": bool(row["is_pareto_restored"]),
        "selected_nodes": row["selected_nodes_json"],
        "achieved_criteria": row["achieved_criteria_json"],
        "deviations": row["deviations_json"],
        "ranking": row["ranking_json"],
        "payoff_table": row["payoff_table_json"],
        "warnings": row["warnings_json"],
        "solve_time_ms": float(row["solve_time_ms"]),
        "correlation_id": str(row["correlation_id"]),
        "created_at": row["created_at"].isoformat(),
        "analytics_status": str(row["analytics_status"]) if row["analytics_status"] is not None else "pending",
        "romero_frontier": row["romero_frontier_json"],
        "weight_sensitivity": row["weight_sensitivity_json"],
        "method_benchmark": row["method_benchmark_json"],
        "infeasibility_report": row["infeasibility_suggestions_json"],
        "pareto_delta": row["pareto_delta_json"],
        "analytics_error": row["error_text"],
    }


async def compare_runs_view(
    engine: AsyncEngine,
    run_ids: list[UUID],
    actor_id: UUID,
    actor_role: UserRole,
) -> list[dict[str, object]]:
    """Compare multiple runs side-by-side after verifying ownership of EVERY run_id."""
    results: list[dict[str, object]] = []
    for run_id in run_ids:
        results.append(await get_run_detail_view(engine, run_id, actor_id, actor_role))
    return results


async def get_outbox_stats_and_events_view(
    engine: AsyncEngine,
    actor_id: UUID,
    actor_role: UserRole,
    correlation_id: UUID | None = None,
) -> dict[str, object]:
    """Return Outbox counts, solver avg timing, and privacy-filtered recent event log."""
    counts_stmt = select(
        outbox_events_table.c.status,
        func.count().label("cnt"),
    ).group_by(outbox_events_table.c.status)

    avg_solve_stmt = select(func.avg(optimization_runs_table.c.solve_time_ms))

    events_stmt = select(outbox_events_table).order_by(outbox_events_table.c.seq_id.desc()).limit(50)
    if actor_role != UserRole.ADMIN:
        events_stmt = events_stmt.where(
            or_(
                outbox_events_table.c.owner_id == actor_id,
                outbox_events_table.c.aggregate_type == "ServerConfiguration",
            )
        )
    if correlation_id is not None:
        events_stmt = events_stmt.where(outbox_events_table.c.correlation_id == correlation_id)

    async with engine.connect() as conn:
        count_rows = (await conn.execute(counts_stmt)).mappings().all()
        avg_solve = await conn.scalar(avg_solve_stmt)
        event_rows = (await conn.execute(events_stmt)).mappings().all()

    status_counts = {str(r["status"]): int(r["cnt"]) for r in count_rows}
    return {
        "outbox_pending": status_counts.get("pending", 0),
        "outbox_published": status_counts.get("published", 0),
        "avg_solve_ms": round(float(avg_solve), 2) if avg_solve is not None else 0.0,
        "events": [
            {
                "seq_id": int(r["seq_id"]),
                "event_id": str(r["event_id"]),
                "event_type": str(r["event_type"]),
                "aggregate_type": str(r["aggregate_type"]),
                "aggregate_id": str(r["aggregate_id"]),
                "correlation_id": str(r["correlation_id"]),
                "causation_id": str(r["causation_id"]) if r["causation_id"] is not None else None,
                "status": str(r["status"]),
                "created_at": r["created_at"].isoformat(),
                "published_at": r["published_at"].isoformat() if r["published_at"] is not None else None,
            }
            for r in event_rows
        ],
    }
