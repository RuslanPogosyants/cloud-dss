"""Four immutable domain business presets for quick scenario creation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.value_objects import CRITERION_DIRECTIONS
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings
from cloud_dss.domain.value_objects import sla_percent_to_downtime_min


@dataclass(frozen=True, slots=True)
class ScenarioPreset:
    """Immutable business preset defining typical goals, limits, and solver mode."""

    code: str
    title: str
    description: str
    goals: tuple[GoalSpec, ...]
    hard_constraints: HardConstraints
    settings: OptimizationSettings


def _build_goals(
    targets: dict[CriterionKey, float],
    weights: dict[CriterionKey, float],
) -> tuple[GoalSpec, ...]:
    return tuple(
        GoalSpec(
            criterion=key,
            target_value=targets[key],
            weight=weights[key],
            direction=CRITERION_DIRECTIONS[key],
        )
        for key in CriterionKey
    )


SCENARIO_PRESETS: Final[tuple[ScenarioPreset, ...]] = (
    ScenarioPreset(
        code="fintech_fz152",
        title="Финтех / ФЗ-152",
        description="Отказоустойчивый кластер с обязательным соответствием ФЗ-152, высоким SLA и защищённостью.",
        goals=_build_goals(
            targets={
                CriterionKey.MONTHLY_COST_RUB: 110_000.0,
                CriterionKey.VCPU: 48.0,
                CriterionKey.RAM_GB: 192.0,
                CriterionKey.NVME_GB: 3000.0,
                CriterionKey.ANNUAL_DOWNTIME_MIN: sla_percent_to_downtime_min(99.98),
                CriterionKey.LATENCY_MS: 7.0,
                CriterionKey.NETWORK_GBPS: 30.0,
                CriterionKey.SECURITY_SCORE: 10.0,
            },
            weights={
                CriterionKey.MONTHLY_COST_RUB: 0.14,
                CriterionKey.VCPU: 0.10,
                CriterionKey.RAM_GB: 0.12,
                CriterionKey.NVME_GB: 0.08,
                CriterionKey.ANNUAL_DOWNTIME_MIN: 0.18,
                CriterionKey.LATENCY_MS: 0.12,
                CriterionKey.NETWORK_GBPS: 0.08,
                CriterionKey.SECURITY_SCORE: 0.18,
            },
        ),
        hard_constraints=HardConstraints(
            max_monthly_cost_rub=260_000.0,
            min_vcpu=16,
            min_ram_gb=64,
            min_nvme_gb=1000,
            max_annual_downtime_min=sla_percent_to_downtime_min(99.90),
            max_latency_ms=20.0,
            min_security_score=8,
            is_fz152_required=True,
            min_nodes=2,
            max_nodes=8,
            is_ha_required=True,
            min_distinct_providers=1,
        ),
        settings=OptimizationSettings(
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=NormalizationMethod.PAYOFF_TABLE,
            alpha=0.0,
            is_pareto_restoration_enabled=True,
        ),
    ),
    ScenarioPreset(
        code="startup_mvp",
        title="Стартап MVP",
        description="Экономичная инфраструктура для быстрого запуска продукта с минимальными затратами.",
        goals=_build_goals(
            targets={
                CriterionKey.MONTHLY_COST_RUB: 28_000.0,
                CriterionKey.VCPU: 8.0,
                CriterionKey.RAM_GB: 32.0,
                CriterionKey.NVME_GB: 400.0,
                CriterionKey.ANNUAL_DOWNTIME_MIN: sla_percent_to_downtime_min(99.90),
                CriterionKey.LATENCY_MS: 25.0,
                CriterionKey.NETWORK_GBPS: 5.0,
                CriterionKey.SECURITY_SCORE: 7.0,
            },
            weights={
                CriterionKey.MONTHLY_COST_RUB: 0.30,
                CriterionKey.VCPU: 0.14,
                CriterionKey.RAM_GB: 0.16,
                CriterionKey.NVME_GB: 0.10,
                CriterionKey.ANNUAL_DOWNTIME_MIN: 0.08,
                CriterionKey.LATENCY_MS: 0.08,
                CriterionKey.NETWORK_GBPS: 0.06,
                CriterionKey.SECURITY_SCORE: 0.08,
            },
        ),
        hard_constraints=HardConstraints(
            max_monthly_cost_rub=65_000.0,
            min_vcpu=4,
            min_ram_gb=16,
            min_nvme_gb=200,
            min_nodes=1,
            max_nodes=3,
            is_ha_required=False,
            min_distinct_providers=1,
        ),
        settings=OptimizationSettings(
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=NormalizationMethod.PAYOFF_TABLE,
            alpha=0.0,
            is_pareto_restoration_enabled=True,
        ),
    ),
    ScenarioPreset(
        code="ml_data_analytics",
        title="ML / Data Analytics",
        description="Вычислительный кластер с высоким объёмом vCPU, RAM, NVMe-хранилища и пропускной способности.",
        goals=_build_goals(
            targets={
                CriterionKey.MONTHLY_COST_RUB: 260_000.0,
                CriterionKey.VCPU: 96.0,
                CriterionKey.RAM_GB: 384.0,
                CriterionKey.NVME_GB: 8000.0,
                CriterionKey.ANNUAL_DOWNTIME_MIN: sla_percent_to_downtime_min(99.90),
                CriterionKey.LATENCY_MS: 20.0,
                CriterionKey.NETWORK_GBPS: 40.0,
                CriterionKey.SECURITY_SCORE: 8.0,
            },
            weights={
                CriterionKey.MONTHLY_COST_RUB: 0.12,
                CriterionKey.VCPU: 0.22,
                CriterionKey.RAM_GB: 0.24,
                CriterionKey.NVME_GB: 0.18,
                CriterionKey.ANNUAL_DOWNTIME_MIN: 0.05,
                CriterionKey.LATENCY_MS: 0.05,
                CriterionKey.NETWORK_GBPS: 0.08,
                CriterionKey.SECURITY_SCORE: 0.06,
            },
        ),
        hard_constraints=HardConstraints(
            max_monthly_cost_rub=420_000.0,
            min_vcpu=48,
            min_ram_gb=192,
            min_nvme_gb=4000,
            min_nodes=2,
            max_nodes=10,
            is_ha_required=True,
            min_distinct_providers=1,
        ),
        settings=OptimizationSettings(
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=NormalizationMethod.PAYOFF_TABLE,
            alpha=0.0,
            is_pareto_restoration_enabled=True,
        ),
    ),
    ScenarioPreset(
        code="ecommerce_highload",
        title="E-commerce High-Load",
        description="Мультиоблачный высоконагруженный кластер с геодиверсификацией, низкой задержкой и HA.",
        goals=_build_goals(
            targets={
                CriterionKey.MONTHLY_COST_RUB: 210_000.0,
                CriterionKey.VCPU: 48.0,
                CriterionKey.RAM_GB: 192.0,
                CriterionKey.NVME_GB: 3000.0,
                CriterionKey.ANNUAL_DOWNTIME_MIN: sla_percent_to_downtime_min(99.95),
                CriterionKey.LATENCY_MS: 10.0,
                CriterionKey.NETWORK_GBPS: 35.0,
                CriterionKey.SECURITY_SCORE: 8.0,
            },
            weights={
                CriterionKey.MONTHLY_COST_RUB: 0.14,
                CriterionKey.VCPU: 0.12,
                CriterionKey.RAM_GB: 0.14,
                CriterionKey.NVME_GB: 0.08,
                CriterionKey.ANNUAL_DOWNTIME_MIN: 0.16,
                CriterionKey.LATENCY_MS: 0.16,
                CriterionKey.NETWORK_GBPS: 0.12,
                CriterionKey.SECURITY_SCORE: 0.08,
            },
        ),
        hard_constraints=HardConstraints(
            max_monthly_cost_rub=320_000.0,
            min_vcpu=32,
            min_ram_gb=128,
            max_latency_ms=18.0,
            min_nodes=2,
            max_nodes=10,
            is_ha_required=True,
            min_distinct_providers=2,
        ),
        settings=OptimizationSettings(
            mode=OptimizationMode.CLUSTER_SYNTHESIS,
            normalization=NormalizationMethod.PAYOFF_TABLE,
            alpha=0.0,
            is_pareto_restoration_enabled=True,
        ),
    ),
)


def get_presets() -> tuple[ScenarioPreset, ...]:
    """Return all immutable business scenario presets."""
    return SCENARIO_PRESETS
