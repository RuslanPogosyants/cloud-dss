"""Integration tests for idempotent 28-server catalog & demo user seeder."""

from __future__ import annotations

import pytest
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from cloud_dss.adapters.orm import decision_scenarios_table
from cloud_dss.adapters.orm import server_configurations_table
from cloud_dss.adapters.orm import users_table
from cloud_dss.config import Settings
from cloud_dss.entrypoints.seed import seed_database
from cloud_dss.service_layer.views import ServerCatalogFilter
from cloud_dss.service_layer.views import list_servers_view


@pytest.mark.integration
async def test_seed_is_idempotent_with_28_servers_and_contains_dominated_configs(
    pg_engine: AsyncEngine,
) -> None:
    settings = Settings(
        app_env="test",
        seed_demo_users=True,
        demo_analyst_email="analyst@cloud-dss.local",
        demo_admin_email="admin@cloud-dss.local",
    )

    await seed_database(pg_engine, settings)
    await seed_database(pg_engine, settings)  # idempotent second run

    async with pg_engine.connect() as conn:
        server_count = await conn.scalar(select(func.count()).select_from(server_configurations_table))
        user_count = await conn.scalar(select(func.count()).select_from(users_table))
        scenario_count = await conn.scalar(select(func.count()).select_from(decision_scenarios_table))

    assert server_count == 28
    assert user_count == 2
    assert scenario_count is not None and scenario_count >= 2

    all_servers = await list_servers_view(pg_engine, ServerCatalogFilter())
    pareto_servers = await list_servers_view(pg_engine, ServerCatalogFilter(is_only_pareto_efficient=True))
    assert len(all_servers) == 28
    assert 0 < len(pareto_servers) < len(all_servers)


@pytest.mark.integration
async def test_seed_skips_demo_users_when_seed_demo_users_disabled(pg_engine: AsyncEngine) -> None:
    settings = Settings(app_env="test", seed_demo_users=False)

    await seed_database(pg_engine, settings)

    async with pg_engine.connect() as conn:
        server_count = await conn.scalar(select(func.count()).select_from(server_configurations_table))
        user_count = await conn.scalar(select(func.count()).select_from(users_table))
        scenario_count = await conn.scalar(select(func.count()).select_from(decision_scenarios_table))

    assert server_count == 28
    assert user_count == 0
    assert scenario_count == 0
