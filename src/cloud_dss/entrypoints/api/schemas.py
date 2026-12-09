"""Strict Pydantic v2 request/response schemas (extra='forbid' on all mutation inputs)."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import GoalDirection
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import OptimizationSettings


class StrictInputModel(BaseModel):
    """Base model forbidding unexpected fields to prevent mass-assignment."""

    model_config = ConfigDict(extra="forbid")


class RegisterRequest(StrictInputModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=1, max_length=120)


class LoginRequest(StrictInputModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class UpdateProfileRequest(StrictInputModel):
    full_name: str = Field(min_length=1, max_length=120)
    default_normalization: NormalizationMethod
    default_mode: OptimizationMode


class ServerWriteRequest(StrictInputModel):
    provider: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=160)
    region: str = Field(min_length=1, max_length=64)
    is_fz152_compliant: bool = False
    monthly_cost_rub: float
    vcpu: int
    ram_gb: int
    nvme_gb: int
    sla_percent: float
    latency_ms: float
    network_gbps: float
    security_score: int

    def to_criteria_vector(self) -> CriteriaVector:
        return CriteriaVector(
            monthly_cost_rub=self.monthly_cost_rub,
            vcpu=self.vcpu,
            ram_gb=self.ram_gb,
            nvme_gb=self.nvme_gb,
            sla_percent=self.sla_percent,
            latency_ms=self.latency_ms,
            network_gbps=self.network_gbps,
            security_score=self.security_score,
        )


class GoalSpecInput(StrictInputModel):
    criterion: CriterionKey
    target_value: float
    weight: float
    direction: GoalDirection

    def to_domain(self) -> GoalSpec:
        return GoalSpec(
            criterion=self.criterion,
            target_value=self.target_value,
            weight=self.weight,
            direction=self.direction,
        )


class HardConstraintsInput(StrictInputModel):
    max_monthly_cost_rub: float | None = None
    min_vcpu: int | None = None
    min_ram_gb: int | None = None
    min_nvme_gb: int | None = None
    max_annual_downtime_min: float | None = None
    max_latency_ms: float | None = None
    min_network_gbps: float | None = None
    min_security_score: int | None = None
    is_fz152_required: bool = False
    allowed_regions: list[str] = Field(default_factory=list)
    allowed_providers: list[str] = Field(default_factory=list)
    min_nodes: int = 1
    max_nodes: int = 10
    is_ha_required: bool = False
    min_distinct_providers: int = 1

    def to_domain(self) -> HardConstraints:
        return HardConstraints(
            max_monthly_cost_rub=self.max_monthly_cost_rub,
            min_vcpu=self.min_vcpu,
            min_ram_gb=self.min_ram_gb,
            min_nvme_gb=self.min_nvme_gb,
            max_annual_downtime_min=self.max_annual_downtime_min,
            max_latency_ms=self.max_latency_ms,
            min_network_gbps=self.min_network_gbps,
            min_security_score=self.min_security_score,
            is_fz152_required=self.is_fz152_required,
            allowed_regions=tuple(self.allowed_regions),
            allowed_providers=tuple(self.allowed_providers),
            min_nodes=self.min_nodes,
            max_nodes=self.max_nodes,
            is_ha_required=self.is_ha_required,
            min_distinct_providers=self.min_distinct_providers,
        )


class OptimizationSettingsInput(StrictInputModel):
    mode: OptimizationMode = OptimizationMode.CLUSTER_SYNTHESIS
    normalization: NormalizationMethod = NormalizationMethod.PAYOFF_TABLE
    alpha: float = 0.0
    is_pareto_restoration_enabled: bool = True

    def to_domain(self) -> OptimizationSettings:
        return OptimizationSettings(
            mode=self.mode,
            normalization=self.normalization,
            alpha=self.alpha,
            is_pareto_restoration_enabled=self.is_pareto_restoration_enabled,
        )


class ScenarioWriteRequest(StrictInputModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    goals: list[GoalSpecInput]
    hard_constraints: HardConstraintsInput
    settings: OptimizationSettingsInput


class CompareRunsRequest(StrictInputModel):
    run_ids: list[UUID] = Field(min_length=1, max_length=10)
