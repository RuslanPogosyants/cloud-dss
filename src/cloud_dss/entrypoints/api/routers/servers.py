"""Cloud server catalog read and admin CRUD endpoints."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter
from fastapi import status

from cloud_dss.domain.commands import ArchiveServerCommand
from cloud_dss.domain.commands import CreateServerCommand
from cloud_dss.domain.commands import UpdateServerCommand
from cloud_dss.entrypoints.api.dependencies import AdminActorDep
from cloud_dss.entrypoints.api.dependencies import ContainerDep
from cloud_dss.entrypoints.api.schemas import ServerWriteRequest
from cloud_dss.service_layer.views import ServerCatalogFilter
from cloud_dss.service_layer.views import get_server_view
from cloud_dss.service_layer.views import list_servers_view

router = APIRouter(prefix="/api/v1/servers", tags=["servers"])


@router.get("")
async def list_servers(
    container: ContainerDep,
    provider: str | None = None,
    region: str | None = None,
    fz152_only: bool = False,
    include_inactive: bool = False,
    only_pareto_efficient: bool = False,
) -> dict[str, object]:
    """List server configurations with optional Pareto-efficiency filtering."""
    items = await list_servers_view(
        container.db_engine,
        ServerCatalogFilter(
            provider=provider,
            region=region,
            is_fz152_only=fz152_only,
            is_include_inactive=include_inactive,
            is_only_pareto_efficient=only_pareto_efficient,
        ),
    )
    return {"items": items, "total": len(items)}


@router.get("/{server_id}")
async def get_server(server_id: UUID, container: ContainerDep) -> dict[str, object]:
    """Get details of a single server configuration."""
    return await get_server_view(container.db_engine, server_id)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_server(
    body: ServerWriteRequest,
    _admin: AdminActorDep,
    container: ContainerDep,
) -> dict[str, object]:
    """Create a new server configuration in the catalog (admin only)."""
    server_id = await container.api_bus.handle_command(
        CreateServerCommand(
            provider=body.provider,
            name=body.name,
            region=body.region,
            is_fz152_compliant=body.is_fz152_compliant,
            specs=body.to_criteria_vector(),
        )
    )
    if not isinstance(server_id, UUID):
        raise RuntimeError("CreateServerCommand did not return UUID")
    return await get_server_view(container.db_engine, server_id)


@router.patch("/{server_id}")
async def update_server(
    server_id: UUID,
    body: ServerWriteRequest,
    _admin: AdminActorDep,
    container: ContainerDep,
) -> dict[str, object]:
    """Update an existing server configuration and trigger catalog invalidation (admin only)."""
    await container.api_bus.handle_command(
        UpdateServerCommand(
            server_id=server_id,
            provider=body.provider,
            name=body.name,
            region=body.region,
            is_fz152_compliant=body.is_fz152_compliant,
            specs=body.to_criteria_vector(),
        )
    )
    return await get_server_view(container.db_engine, server_id)


@router.delete("/{server_id}")
async def archive_server(
    server_id: UUID,
    _admin: AdminActorDep,
    container: ContainerDep,
) -> dict[str, object]:
    """Soft-delete (archive) a server configuration (admin only)."""
    await container.api_bus.handle_command(ArchiveServerCommand(server_id=server_id))
    return await get_server_view(container.db_engine, server_id)
