"""Presets, decision scenarios CRUD, and optimization trigger endpoints."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter
from fastapi import status

from cloud_dss.domain.commands import CreateScenarioCommand
from cloud_dss.domain.commands import DeleteScenarioCommand
from cloud_dss.domain.commands import RunOptimizationCommand
from cloud_dss.domain.commands import UpdateScenarioCommand
from cloud_dss.domain.presets import get_presets
from cloud_dss.entrypoints.api.dependencies import ContainerDep
from cloud_dss.entrypoints.api.dependencies import CurrentActorDep
from cloud_dss.entrypoints.api.metrics import OPTIMIZATION_RUNS_TOTAL
from cloud_dss.entrypoints.api.metrics import SOLVER_DURATION_SECONDS
from cloud_dss.entrypoints.api.schemas import ScenarioWriteRequest
from cloud_dss.service_layer.serialization import serialize_goals
from cloud_dss.service_layer.serialization import serialize_hard_constraints
from cloud_dss.service_layer.serialization import serialize_settings
from cloud_dss.service_layer.views import get_run_detail_view
from cloud_dss.service_layer.views import get_scenario_detail_view
from cloud_dss.service_layer.views import list_scenarios_view

router = APIRouter(prefix="/api/v1", tags=["scenarios"])


@router.get("/presets")
async def list_presets() -> list[dict[str, object]]:
    """Return the 4 immutable business scenario presets."""
    return [
        {
            "code": preset.code,
            "title": preset.title,
            "description": preset.description,
            "goals": serialize_goals(preset.goals),
            "hard_constraints": serialize_hard_constraints(preset.hard_constraints),
            "settings": serialize_settings(preset.settings),
        }
        for preset in get_presets()
    ]


@router.get("/scenarios")
async def list_scenarios(
    actor: CurrentActorDep,
    container: ContainerDep,
) -> dict[str, object]:
    """List scenarios owned by the authenticated user."""
    items = await list_scenarios_view(container.db_engine, actor.user_id)
    return {"items": items, "total": len(items)}


@router.post("/scenarios", status_code=status.HTTP_201_CREATED)
async def create_scenario(
    body: ScenarioWriteRequest,
    actor: CurrentActorDep,
    container: ContainerDep,
) -> dict[str, object]:
    """Create a new decision scenario owned by the authenticated user."""
    scenario_id = await container.api_bus.handle_command(
        CreateScenarioCommand(
            owner_id=actor.user_id,
            title=body.title,
            description=body.description,
            goals=tuple(g.to_domain() for g in body.goals),
            hard_constraints=body.hard_constraints.to_domain(),
            settings=body.settings.to_domain(),
        )
    )
    if not isinstance(scenario_id, UUID):
        raise RuntimeError("CreateScenarioCommand did not return UUID")
    return await get_scenario_detail_view(container.db_engine, scenario_id, actor.user_id, actor.role)


@router.get("/scenarios/{scenario_id}")
async def get_scenario(
    scenario_id: UUID,
    actor: CurrentActorDep,
    container: ContainerDep,
) -> dict[str, object]:
    """Return scenario details and recent optimization runs (owner or admin)."""
    return await get_scenario_detail_view(container.db_engine, scenario_id, actor.user_id, actor.role)


@router.patch("/scenarios/{scenario_id}")
async def update_scenario(
    scenario_id: UUID,
    body: ScenarioWriteRequest,
    actor: CurrentActorDep,
    container: ContainerDep,
) -> dict[str, object]:
    """Update a scenario configuration (owner or admin; marks scenario stale)."""
    await container.api_bus.handle_command(
        UpdateScenarioCommand(
            scenario_id=scenario_id,
            actor_id=actor.user_id,
            actor_role=actor.role,
            title=body.title,
            description=body.description,
            goals=tuple(g.to_domain() for g in body.goals),
            hard_constraints=body.hard_constraints.to_domain(),
            settings=body.settings.to_domain(),
        )
    )
    return await get_scenario_detail_view(container.db_engine, scenario_id, actor.user_id, actor.role)


@router.delete("/scenarios/{scenario_id}")
async def delete_scenario(
    scenario_id: UUID,
    actor: CurrentActorDep,
    container: ContainerDep,
) -> dict[str, object]:
    """Delete a scenario owned by the authenticated user (or admin)."""
    await container.api_bus.handle_command(
        DeleteScenarioCommand(
            scenario_id=scenario_id,
            actor_id=actor.user_id,
            actor_role=actor.role,
        )
    )
    return {"deleted_id": str(scenario_id)}


@router.post("/scenarios/{scenario_id}/optimize")
async def optimize_scenario(
    scenario_id: UUID,
    actor: CurrentActorDep,
    container: ContainerDep,
) -> dict[str, object]:
    """Run Chebyshev / Extended GP optimization and enqueue async worker analytics."""
    run_id = await container.api_bus.handle_command(
        RunOptimizationCommand(
            scenario_id=scenario_id,
            actor_id=actor.user_id,
            actor_role=actor.role,
        )
    )
    if not isinstance(run_id, UUID):
        raise RuntimeError("RunOptimizationCommand did not return UUID")
    run_view = await get_run_detail_view(container.db_engine, run_id, actor.user_id, actor.role)
    mode_str = str(run_view.get("mode", "unknown"))
    status_str = str(run_view.get("status", "unknown"))
    solve_ms = run_view.get("solve_time_ms")
    OPTIMIZATION_RUNS_TOTAL.labels(mode=mode_str, status=status_str).inc()
    if isinstance(solve_ms, (int, float)):
        SOLVER_DURATION_SECONDS.labels(mode=mode_str).observe(float(solve_ms) / 1000.0)
    return run_view
