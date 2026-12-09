"""Unit tests for server catalog command handlers and cache invalidation."""

from __future__ import annotations

from uuid import UUID

from cloud_dss.domain.commands import ArchiveServerCommand
from cloud_dss.domain.commands import CreateServerCommand
from cloud_dss.domain.commands import UpdateServerCommand
from cloud_dss.domain.events import ServerConfigurationArchived
from cloud_dss.domain.events import ServerConfigurationChanged
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.service_layer.handlers import ServiceDependencies
from cloud_dss.service_layer.handlers import build_api_message_bus
from tests.unit.service_layer.fakes import FakeCache
from tests.unit.service_layer.fakes import FakeOptimizationEngine
from tests.unit.service_layer.fakes import FakePasswordHasher
from tests.unit.service_layer.fakes import FakeUnitOfWork


async def test_catalog_update_and_archive_drain_events_and_invalidate_catalog_cache() -> None:
    uow = FakeUnitOfWork()
    cache = FakeCache()
    cache.store["catalog:all"] = {"items": []}
    deps = ServiceDependencies(
        uow_factory=lambda: uow,
        engine=FakeOptimizationEngine(),
        cache=cache,
        password_hasher=FakePasswordHasher(),
    )
    bus = build_api_message_bus(deps)

    server_id = await bus.handle_command(
        CreateServerCommand(
            provider="Selectel",
            name="sel-8-32",
            region="ru-1",
            is_fz152_compliant=True,
            specs=CriteriaVector(30_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 8),
        )
    )
    assert isinstance(server_id, UUID)

    await bus.handle_command(
        UpdateServerCommand(
            server_id=server_id,
            provider="Selectel",
            name="sel-8-32",
            region="ru-1",
            is_fz152_compliant=True,
            specs=CriteriaVector(42_000.0, 8, 32, 500, 99.95, 10.0, 10.0, 8),
        )
    )
    await bus.handle_command(ArchiveServerCommand(server_id=server_id))

    assert [type(e) for e in uow.outbox_events] == [
        ServerConfigurationChanged,
        ServerConfigurationArchived,
    ]
    assert "catalog:" in cache.deleted_prefixes
    assert "catalog:all" not in cache.store
    assert uow._servers_store[server_id].is_active is False
    assert uow._servers_store[server_id].version_number == 3
