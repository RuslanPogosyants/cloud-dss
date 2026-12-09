"""Integration tests for Transactional Outbox, Optimistic Locking, and Security."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.asyncio import async_sessionmaker

from cloud_dss.adapters.orm import optimization_run_servers_table
from cloud_dss.adapters.orm import outbox_events_table
from cloud_dss.adapters.orm import run_analytics_views_table
from cloud_dss.adapters.security import Argon2PasswordHasher
from cloud_dss.adapters.security import JwtTokenService
from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import OptimizationStatus
from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.exceptions import AuthenticationError
from cloud_dss.domain.exceptions import ConcurrencyError
from cloud_dss.domain.model import DecisionScenario
from cloud_dss.domain.model import OptimizationRun
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.model import ServerSpecUpdate
from cloud_dss.domain.model import User
from cloud_dss.domain.value_objects import CRITERION_DIRECTIONS
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings
from cloud_dss.domain.value_objects import SelectedNode
from cloud_dss.service_layer.sqlalchemy_uow import SqlAlchemyUnitOfWork


def _goals() -> tuple[GoalSpec, ...]:
    targets = {
        CriterionKey.MONTHLY_COST_RUB: 100_000.0,
        CriterionKey.VCPU: 16.0,
        CriterionKey.RAM_GB: 64.0,
        CriterionKey.NVME_GB: 1000.0,
        CriterionKey.ANNUAL_DOWNTIME_MIN: 262.8,
        CriterionKey.LATENCY_MS: 20.0,
        CriterionKey.NETWORK_GBPS: 10.0,
        CriterionKey.SECURITY_SCORE: 8.0,
    }
    return tuple(
        GoalSpec(
            criterion=key,
            target_value=targets[key],
            weight=1.0,
            direction=CRITERION_DIRECTIONS[key],
        )
        for key in CriterionKey
    )


def _specs(cost: float = 30_000.0) -> CriteriaVector:
    return CriteriaVector(cost, 8, 32, 500, 99.95, 10.0, 10.0, 8)


@pytest.mark.integration
async def test_uow_commits_run_analytics_server_links_and_outbox_atomically(
    pg_engine: AsyncEngine,
) -> None:
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(pg_engine, expire_on_commit=False)
    corr_id = uuid4()

    async with SqlAlchemyUnitOfWork(factory) as uow:
        user = User(id=uuid4(), email="u@test.local", password_hash="h", full_name="User")
        server = ServerConfiguration(
            id=uuid4(),
            provider="Selectel",
            name="sel-8-32",
            region="ru-1",
            is_fz152_compliant=True,
            specs=_specs(),
        )
        scenario = DecisionScenario(
            id=uuid4(),
            owner_id=user.id,
            title="Atomic Scenario",
            description="Test",
            goals=_goals(),
            hard_constraints=HardConstraints(min_nodes=2, max_nodes=4, is_ha_required=True),
            settings=OptimizationSettings(),
        )
        await uow.users.add(user)
        await uow.servers.add(server)
        await uow.scenarios.add(scenario)
        await uow.commit()

    async with SqlAlchemyUnitOfWork(factory) as uow:
        loaded = await uow.scenarios.get(scenario.id)
        assert loaded is not None
        expected_ver = loaded.version_number
        run = OptimizationRun(
            id=uuid4(),
            scenario_id=loaded.id,
            owner_id=user.id,
            status=OptimizationStatus.OPTIMAL,
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=NormalizationMethod.PAYOFF_TABLE,
            alpha=0.0,
            lambda_value=0.15,
            lp_relaxation_lambda=0.10,
            integrality_gap=0.33,
            is_pareto_restored=False,
            pareto_delta=None,
            input_snapshot={"goals": []},
            selected_nodes=(
                SelectedNode(
                    server.id,
                    server.version_number,
                    server.provider,
                    server.name,
                    server.region,
                    2,
                    30_000.0,
                ),
            ),
            achieved_criteria=dict.fromkeys(CriterionKey, 1.0),
            deviations=(),
            ranking=(),
            payoff_table=None,
            warnings=(),
            solve_time_ms=11.0,
            correlation_id=corr_id,
            created_at=datetime.now(UTC),
        )
        await uow.runs.add(run)
        await uow.create_pending_analytics(run.id)
        loaded.record_optimization_run(run, correlation_id=corr_id)
        await uow.scenarios.save(loaded, expected_version=expected_ver)
        await uow.commit()

    async with pg_engine.connect() as conn:
        outbox_rows = (await conn.execute(select(outbox_events_table))).mappings().all()
        analytics_rows = (await conn.execute(select(run_analytics_views_table))).mappings().all()
        link_rows = (await conn.execute(select(optimization_run_servers_table))).mappings().all()

    assert len(outbox_rows) == 1
    assert outbox_rows[0]["event_type"] == "OptimizationCompleted"
    assert outbox_rows[0]["status"] == "pending"
    assert len(analytics_rows) == 1
    assert analytics_rows[0]["status"] == "pending"
    assert len(link_rows) == 1
    assert link_rows[0]["server_id"] == server.id
    assert link_rows[0]["server_version"] == 1


@pytest.mark.integration
async def test_uow_rollback_discards_aggregate_and_outbox_events(pg_engine: AsyncEngine) -> None:
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(pg_engine, expire_on_commit=False)
    server = ServerConfiguration(
        id=uuid4(),
        provider="VK Cloud",
        name="vk-temp",
        region="ru-msk",
        is_fz152_compliant=True,
        specs=_specs(),
    )

    with pytest.raises(RuntimeError, match="boom"):
        async with SqlAlchemyUnitOfWork(factory) as uow:
            await uow.servers.add(server)
            server.update_specs(
                ServerSpecUpdate("VK Cloud", "vk-temp", "ru-msk", True, _specs(40_000.0)),
                correlation_id=uuid4(),
            )
            raise RuntimeError("boom")

    async with SqlAlchemyUnitOfWork(factory) as uow:
        assert await uow.servers.get(server.id) is None
    async with pg_engine.connect() as conn:
        outbox_rows = (await conn.execute(select(outbox_events_table))).all()
    assert outbox_rows == []


@pytest.mark.integration
async def test_uow_optimistic_locking_raises_concurrency_error_on_stale_version(
    pg_engine: AsyncEngine,
) -> None:
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(pg_engine, expire_on_commit=False)
    server = ServerConfiguration(
        id=uuid4(),
        provider="Yandex Cloud",
        name="yc-lock",
        region="ru-central1",
        is_fz152_compliant=True,
        specs=_specs(25_000.0),
    )
    async with SqlAlchemyUnitOfWork(factory) as uow:
        await uow.servers.add(server)
        await uow.commit()

    # Concurrent update 1 succeeds (v1 -> v2)
    async with SqlAlchemyUnitOfWork(factory) as uow1:
        s1 = await uow1.servers.get(server.id)
        assert s1 is not None
        s1.update_specs(
            ServerSpecUpdate("Yandex Cloud", "yc-lock", "ru-central1", True, _specs(35_000.0)),
            correlation_id=uuid4(),
        )
        await uow1.servers.save(s1, expected_version=1)
        await uow1.commit()

    # Stale update 2 trying to write with expected_version=1 fails with ConcurrencyError
    async with SqlAlchemyUnitOfWork(factory) as uow2:
        s2 = await uow2.servers.get(server.id)
        assert s2 is not None
        s2.update_specs(
            ServerSpecUpdate("Yandex Cloud", "yc-lock", "ru-central1", True, _specs(50_000.0)),
            correlation_id=uuid4(),
        )
        with pytest.raises(ConcurrencyError):
            await uow2.servers.save(s2, expected_version=1)


def test_security_argon2_and_jwt_roundtrip_and_invalid_token_rejection() -> None:
    hasher = Argon2PasswordHasher()
    hashed = hasher.hash_password("SuperSecret123!")
    assert hasher.verify_password("SuperSecret123!", hashed) is True
    assert hasher.verify_password("WrongPassword", hashed) is False

    token_svc = JwtTokenService(secret="a-secret-key-at-least-32-characters-long", ttl_hours=1)
    uid = uuid4()
    token = token_svc.create_access_token(uid, UserRole.ADMIN)
    payload = token_svc.decode_access_token(token)
    assert payload.user_id == uid
    assert payload.role == UserRole.ADMIN

    with pytest.raises(AuthenticationError):
        token_svc.decode_access_token("not.a.valid.jwt")
