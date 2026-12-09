"""Optimization run details, side-by-side comparison, and safe LP/JSON export endpoints."""

from __future__ import annotations

import asyncio
import json
from uuid import UUID

from fastapi import APIRouter
from fastapi import Response

from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.exceptions import AuthorizationError
from cloud_dss.domain.exceptions import NotFoundError
from cloud_dss.entrypoints.api.dependencies import ContainerDep
from cloud_dss.entrypoints.api.dependencies import CurrentActorDep
from cloud_dss.entrypoints.api.schemas import CompareRunsRequest
from cloud_dss.service_layer.serialization import deserialize_problem_snapshot
from cloud_dss.service_layer.views import compare_runs_view
from cloud_dss.service_layer.views import get_run_detail_view

router = APIRouter(prefix="/api/v1/runs", tags=["runs"])


@router.get("/{run_id}")
async def get_run(
    run_id: UUID,
    actor: CurrentActorDep,
    container: ContainerDep,
) -> dict[str, object]:
    """Fetch complete optimization run with async analytics (owner or admin)."""
    run_view = await get_run_detail_view(container.db_engine, run_id, actor.user_id, actor.role)
    # Check Redis read-model cache with strict owner_id verification
    cached = await container.cache.get_json(f"run_analytics:{run_id}")
    if cached is not None:
        cached_owner = cached.get("owner_id")
        is_owner_match = isinstance(cached_owner, str) and cached_owner == str(actor.user_id)
        if is_owner_match or actor.role == UserRole.ADMIN:
            if run_view.get("romero_frontier") is None and cached.get("romero_frontier") is not None:
                run_view["romero_frontier"] = cached["romero_frontier"]
            if run_view.get("weight_sensitivity") is None and cached.get("weight_sensitivity") is not None:
                run_view["weight_sensitivity"] = cached["weight_sensitivity"]
            if run_view.get("method_benchmark") is None and cached.get("method_benchmark") is not None:
                run_view["method_benchmark"] = cached["method_benchmark"]
    return run_view


@router.get("/{run_id}/export.lp")
async def export_run_lp(
    run_id: UUID,
    actor: CurrentActorDep,
    container: ContainerDep,
) -> Response:
    """Export safe ASCII-indexed CPLEX LP model for an optimization run (owner or admin)."""
    async with container.uow_factory() as uow:
        run = await uow.runs.get(run_id)
    if run is None:
        raise NotFoundError("Расчёт не найден")
    if run.owner_id != actor.user_id and actor.role != UserRole.ADMIN:
        raise AuthorizationError("Нет доступа к экспорту чужого расчёта")
    problem = deserialize_problem_snapshot(run.input_snapshot)
    lp_text = await asyncio.to_thread(container.solver_engine.export_lp_model, problem)
    return Response(
        content=lp_text,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="run_{run_id}.lp"'},
    )


@router.get("/{run_id}/export.json")
async def export_run_json(
    run_id: UUID,
    actor: CurrentActorDep,
    container: ContainerDep,
) -> Response:
    """Export complete optimization run snapshot as downloadable JSON (owner or admin)."""
    run_view = await get_run_detail_view(container.db_engine, run_id, actor.user_id, actor.role)
    encoded = json.dumps(run_view, ensure_ascii=False, indent=2)
    return Response(
        content=encoded,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="run_{run_id}.json"'},
    )


@router.post("/compare")
async def compare_runs(
    body: CompareRunsRequest,
    actor: CurrentActorDep,
    container: ContainerDep,
) -> dict[str, object]:
    """Compare multiple runs side-by-side after verifying ownership of every run_id."""
    runs = await compare_runs_view(container.db_engine, body.run_ids, actor.user_id, actor.role)
    return {"runs": runs}
