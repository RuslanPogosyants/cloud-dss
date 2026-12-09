"""Idempotent CLI seeder for the 28-server cloud catalog, demo users, and starter scenarios."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from typing import Final
from uuid import UUID
from uuid import uuid5

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.ext.asyncio import create_async_engine

from cloud_dss.adapters.orm import decision_scenarios_table
from cloud_dss.adapters.orm import server_configurations_table
from cloud_dss.adapters.orm import users_table
from cloud_dss.adapters.security import Argon2PasswordHasher
from cloud_dss.config import Settings
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.presets import SCENARIO_PRESETS
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.logging_setup import configure_logging
from cloud_dss.logging_setup import get_logger
from cloud_dss.service_layer.serialization import serialize_goals
from cloud_dss.service_layer.serialization import serialize_hard_constraints
from cloud_dss.service_layer.serialization import serialize_settings

SEED_NAMESPACE: Final[UUID] = UUID("11111111-2222-3333-4444-555555555555")


@dataclass(frozen=True, slots=True)
class _ServerSeedSpec:
    slug: str
    provider: str
    name: str
    region: str
    is_fz152_compliant: bool
    specs: CriteriaVector


SEED_CATALOG: Final[tuple[_ServerSeedSpec, ...]] = (
    # Yandex Cloud (6 tariffs, including 1 legacy dominated tier)
    _ServerSeedSpec(
        "yc-s3-4-16",
        "Yandex Cloud",
        "YC Standard s3-4-16",
        "ru-central1",
        True,
        CriteriaVector(14_800.0, 4, 16, 250, 99.95, 9.0, 5.0, 9),
    ),
    _ServerSeedSpec(
        "yc-s3-8-32",
        "Yandex Cloud",
        "YC Standard s3-8-32",
        "ru-central1",
        True,
        CriteriaVector(28_900.0, 8, 32, 500, 99.95, 8.5, 10.0, 9),
    ),
    _ServerSeedSpec(
        "yc-s3-16-64",
        "Yandex Cloud",
        "YC Compute s3-16-64",
        "ru-central1",
        True,
        CriteriaVector(56_400.0, 16, 64, 1000, 99.95, 8.0, 15.0, 9),
    ),
    _ServerSeedSpec(
        "yc-m3-32-128",
        "Yandex Cloud",
        "YC HighMem m3-32-128",
        "ru-central1",
        True,
        CriteriaVector(114_000.0, 32, 128, 2000, 99.99, 7.5, 25.0, 10),
    ),
    _ServerSeedSpec(
        "yc-g3-64-256",
        "Yandex Cloud",
        "YC Enterprise g3-64-256",
        "ru-central1",
        True,
        CriteriaVector(228_000.0, 64, 256, 4000, 99.99, 7.0, 40.0, 10),
    ),
    _ServerSeedSpec(
        "yc-legacy-8-32",
        "Yandex Cloud",
        "YC Legacy v2-8-32",
        "ru-central1",
        True,
        CriteriaVector(34_500.0, 8, 32, 400, 99.90, 14.0, 8.0, 8),  # strictly dominated by yc-s3-8-32
    ),
    # Selectel (6 tariffs, including 1 dominated legacy tier)
    _ServerSeedSpec(
        "sel-cl-4-16",
        "Selectel",
        "Selectel Cloud 4-16",
        "ru-spb",
        True,
        CriteriaVector(12_900.0, 4, 16, 240, 99.95, 11.0, 5.0, 9),
    ),
    _ServerSeedSpec(
        "sel-cl-8-32",
        "Selectel",
        "Selectel Cloud 8-32",
        "ru-msk",
        True,
        CriteriaVector(25_800.0, 8, 32, 500, 99.95, 9.5, 10.0, 9),
    ),
    _ServerSeedSpec(
        "sel-cl-16-64",
        "Selectel",
        "Selectel HighFreq 16-64",
        "ru-msk",
        True,
        CriteriaVector(51_200.0, 16, 64, 1000, 99.95, 9.0, 20.0, 9),
    ),
    _ServerSeedSpec(
        "sel-cl-32-128",
        "Selectel",
        "Selectel Pro 32-128",
        "ru-spb",
        True,
        CriteriaVector(99_500.0, 32, 128, 2400, 99.98, 10.0, 25.0, 9),
    ),
    _ServerSeedSpec(
        "sel-cl-48-192",
        "Selectel",
        "Selectel Data 48-192",
        "ru-msk",
        True,
        CriteriaVector(149_000.0, 48, 192, 4000, 99.98, 9.0, 30.0, 9),
    ),
    _ServerSeedSpec(
        "sel-old-4-16",
        "Selectel",
        "Selectel Classic 4-16",
        "ru-spb",
        True,
        CriteriaVector(16_200.0, 4, 16, 200, 99.90, 16.0, 4.0, 8),  # strictly dominated by sel-cl-4-16
    ),
    # VK Cloud (5 tariffs, including 1 dominated tier)
    _ServerSeedSpec(
        "vk-std-4-16",
        "VK Cloud",
        "VK Standard 4-16",
        "ru-msk",
        True,
        CriteriaVector(11_500.0, 4, 16, 200, 99.90, 12.0, 5.0, 8),
    ),
    _ServerSeedSpec(
        "vk-std-8-32",
        "VK Cloud",
        "VK Standard 8-32",
        "ru-msk",
        True,
        CriteriaVector(23_400.0, 8, 32, 450, 99.92, 11.0, 10.0, 8),
    ),
    _ServerSeedSpec(
        "vk-cpu-16-64",
        "VK Cloud",
        "VK Compute 16-64",
        "ru-msk",
        True,
        CriteriaVector(46_800.0, 16, 64, 900, 99.95, 10.5, 15.0, 8),
    ),
    _ServerSeedSpec(
        "vk-mem-32-256",
        "VK Cloud",
        "VK HighMem 32-256",
        "ru-msk",
        True,
        CriteriaVector(118_000.0, 32, 256, 2000, 99.95, 10.5, 20.0, 9),
    ),
    _ServerSeedSpec(
        "vk-legacy-16-64",
        "VK Cloud",
        "VK Legacy G1 16-64",
        "ru-msk",
        True,
        CriteriaVector(58_000.0, 16, 64, 800, 99.90, 18.0, 10.0, 7),  # dominated by vk-cpu-16-64
    ),
    # Timeweb Cloud (5 tariffs, including 1 dominated tier)
    _ServerSeedSpec(
        "tw-eco-2-8",
        "Timeweb Cloud",
        "Timeweb Starter 2-8",
        "ru-spb",
        True,
        CriteriaVector(5_400.0, 2, 8, 120, 99.90, 15.0, 2.5, 7),
    ),
    _ServerSeedSpec(
        "tw-bal-4-16",
        "Timeweb Cloud",
        "Timeweb Balanced 4-16",
        "ru-spb",
        True,
        CriteriaVector(9_800.0, 4, 16, 240, 99.90, 14.0, 5.0, 7),
    ),
    _ServerSeedSpec(
        "tw-perf-8-32",
        "Timeweb Cloud",
        "Timeweb Perf 8-32",
        "ru-msk",
        True,
        CriteriaVector(19_600.0, 8, 32, 500, 99.92, 12.5, 10.0, 7),
    ),
    _ServerSeedSpec(
        "tw-pro-16-64",
        "Timeweb Cloud",
        "Timeweb Pro 16-64",
        "ru-msk",
        True,
        CriteriaVector(38_900.0, 16, 64, 1000, 99.92, 12.0, 15.0, 8),
    ),
    _ServerSeedSpec(
        "tw-old-2-8",
        "Timeweb Cloud",
        "Timeweb HDD 2-8",
        "ru-spb",
        True,
        CriteriaVector(6_900.0, 2, 8, 100, 99.85, 22.0, 1.0, 6),  # dominated by tw-eco-2-8
    ),
    # Bare-Metal & International (6 tariffs: RU Bare-Metal + EU/KZ non-FZ152)
    _ServerSeedSpec(
        "bm-ru-16-64",
        "Bare-Metal RU",
        "BM Xeon-16-64 NVMe",
        "ru-msk",
        True,
        CriteriaVector(41_000.0, 16, 64, 1920, 99.95, 6.5, 10.0, 9),
    ),
    _ServerSeedSpec(
        "bm-ru-32-128",
        "Bare-Metal RU",
        "BM EPYC-32-128 NVMe",
        "ru-msk",
        True,
        CriteriaVector(78_000.0, 32, 128, 3840, 99.98, 6.0, 25.0, 10),
    ),
    _ServerSeedSpec(
        "bm-ru-64-256",
        "Bare-Metal RU",
        "BM DualEPYC-64-256",
        "ru-spb",
        True,
        CriteriaVector(142_000.0, 64, 256, 7680, 99.98, 7.0, 40.0, 9),
    ),
    _ServerSeedSpec(
        "bm-kz-16-64",
        "Bare-Metal KZ",
        "BM Almaty 16-64",
        "kz-ala",
        False,
        CriteriaVector(34_000.0, 16, 64, 1600, 99.95, 32.0, 10.0, 8),
    ),
    _ServerSeedSpec(
        "eu-hetz-16-64",
        "EuroCloud",
        "EuroCloud AX-16-64",
        "eu-central",
        False,
        CriteriaVector(27_500.0, 16, 64, 2000, 99.95, 42.0, 20.0, 8),
    ),
    _ServerSeedSpec(
        "eu-hetz-32-128",
        "EuroCloud",
        "EuroCloud AX-32-128",
        "eu-central",
        False,
        CriteriaVector(54_000.0, 32, 128, 4000, 99.99, 44.0, 25.0, 8),
    ),
)


def seed_uuid(key: str) -> UUID:
    """Return a deterministic UUIDv5 for idempotent seeding."""
    return uuid5(SEED_NAMESPACE, key)


async def seed_database(engine: AsyncEngine, settings: Settings) -> None:
    """Idempotently populate the 28-server catalog and optional demo accounts/scenarios."""
    now = datetime.now(UTC)
    hasher = Argon2PasswordHasher()

    async with engine.begin() as conn:
        for item in SEED_CATALOG:
            stmt = (
                pg_insert(server_configurations_table)
                .values(
                    id=seed_uuid(f"server:{item.slug}"),
                    provider=item.provider,
                    name=item.name,
                    region=item.region,
                    is_fz152_compliant=item.is_fz152_compliant,
                    monthly_cost_rub=item.specs.monthly_cost_rub,
                    vcpu=item.specs.vcpu,
                    ram_gb=item.specs.ram_gb,
                    nvme_gb=item.specs.nvme_gb,
                    sla_percent=item.specs.sla_percent,
                    latency_ms=item.specs.latency_ms,
                    network_gbps=item.specs.network_gbps,
                    security_score=item.specs.security_score,
                    is_active=True,
                    version_number=1,
                    updated_at=now,
                )
                .on_conflict_do_nothing(index_elements=["id"])
            )
            await conn.execute(stmt)

        if not settings.seed_demo_users:
            return

        analyst_id = seed_uuid(f"user:{settings.demo_analyst_email.lower()}")
        admin_id = seed_uuid(f"user:{settings.demo_admin_email.lower()}")
        analyst_hash = await asyncio.to_thread(hasher.hash_password, settings.demo_analyst_password)
        admin_hash = await asyncio.to_thread(hasher.hash_password, settings.demo_admin_password)

        demo_users = (
            {
                "id": analyst_id,
                "email": settings.demo_analyst_email.lower(),
                "password_hash": analyst_hash,
                "full_name": "Демо Аналитик СППР",
                "role": UserRole.ANALYST.value,
                "default_normalization": NormalizationMethod.PAYOFF_TABLE.value,
                "default_mode": OptimizationMode.CLUSTER_SYNTHESIS.value,
                "created_at": now,
            },
            {
                "id": admin_id,
                "email": settings.demo_admin_email.lower(),
                "password_hash": admin_hash,
                "full_name": "Администратор Каталога",
                "role": UserRole.ADMIN.value,
                "default_normalization": NormalizationMethod.PAYOFF_TABLE.value,
                "default_mode": OptimizationMode.CLUSTER_SYNTHESIS.value,
                "created_at": now,
            },
        )
        for user_row in demo_users:
            await conn.execute(
                pg_insert(users_table).values(**user_row).on_conflict_do_nothing(index_elements=["email"])
            )

        for preset in SCENARIO_PRESETS[:2]:
            scenario_stmt = (
                pg_insert(decision_scenarios_table)
                .values(
                    id=seed_uuid(f"scenario:demo:{preset.code}"),
                    owner_id=analyst_id,
                    title=f"{preset.title} (Демо)",
                    description=preset.description,
                    goals_json=serialize_goals(preset.goals),
                    hard_constraints_json=serialize_hard_constraints(preset.hard_constraints),
                    settings_json=serialize_settings(preset.settings),
                    is_stale=False,
                    stale_reason=None,
                    latest_run_id=None,
                    version_number=1,
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_nothing(index_elements=["id"])
            )
            await conn.execute(scenario_stmt)


async def _run_cli() -> None:
    configure_logging("cloud_dss_seed")
    settings = Settings()
    engine = create_async_engine(settings.database_url, future=True)
    try:
        await seed_database(engine, settings)
        get_logger().info(
            "database_seed_completed",
            extra={
                "server_count": len(SEED_CATALOG),
                "is_demo_users_seeded": settings.seed_demo_users,
            },
        )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_run_cli())
