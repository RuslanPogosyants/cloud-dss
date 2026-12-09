"""Typed JSON serialization and deterministic cache key hashing helpers."""

from __future__ import annotations

import hashlib
import json
from uuid import UUID

from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import GoalDirection
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.exceptions import ValidationError
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.ports import OptimizationProblem
from cloud_dss.domain.value_objects import CriteriaVector
from cloud_dss.domain.value_objects import DiscreteRankingItem
from cloud_dss.domain.value_objects import GoalDeviation
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import InfeasibilityReport
from cloud_dss.domain.value_objects import MethodBenchmarkItem
from cloud_dss.domain.value_objects import OptimizationSettings
from cloud_dss.domain.value_objects import ParetoDelta
from cloud_dss.domain.value_objects import PayoffTable
from cloud_dss.domain.value_objects import RomeroPoint
from cloud_dss.domain.value_objects import SelectedNode
from cloud_dss.domain.value_objects import WeightSensitivityPoint


def as_dict(value: object, context: str) -> dict[str, object]:
    """Narrow an unknown JSON value into a string-keyed dict."""
    if not isinstance(value, dict):
        raise ValidationError(f"Expected dict for {context}")
    return {str(k): v for k, v in value.items()}


def as_list(value: object, context: str) -> list[object]:
    """Narrow an unknown JSON value into a list."""
    if not isinstance(value, list):
        raise ValidationError(f"Expected list for {context}")
    return value


def as_float(value: object, context: str) -> float:
    """Narrow an unknown JSON value into a float."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"Expected float for {context}")
    return float(value)


def as_int(value: object, context: str) -> int:
    """Narrow an unknown JSON value into an int."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"Expected int for {context}")
    return value


def as_str(value: object, context: str) -> str:
    """Narrow an unknown JSON value into a str."""
    if not isinstance(value, str):
        raise ValidationError(f"Expected str for {context}")
    return value


def as_bool(value: object, context: str) -> bool:
    """Narrow an unknown JSON value into a bool."""
    if not isinstance(value, bool):
        raise ValidationError(f"Expected bool for {context}")
    return value


def as_optional_float(value: object, context: str) -> float | None:
    if value is None:
        return None
    return as_float(value, context)


def as_optional_int(value: object, context: str) -> int | None:
    if value is None:
        return None
    return as_int(value, context)


def compute_catalog_fingerprint(servers: list[ServerConfiguration]) -> str:
    """Compute deterministic SHA-256 fingerprint from active (server_id, version_number) pairs."""
    pairs = sorted((str(srv.id), srv.version_number) for srv in servers if srv.is_active)
    encoded = json.dumps(pairs, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


def compute_constraints_hash(constraints: HardConstraints) -> str:
    """Compute deterministic SHA-256 hash of hard constraints for Payoff cache keying."""
    raw = serialize_hard_constraints(constraints)
    encoded = json.dumps(raw, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


def build_payoff_cache_key(
    servers: list[ServerConfiguration],
    mode: OptimizationMode,
    constraints: HardConstraints,
) -> str:
    """Build versioned Payoff Table cache key guaranteeing zero stale-read window."""
    fingerprint = compute_catalog_fingerprint(servers)
    constraints_hash = compute_constraints_hash(constraints)
    return f"payoff:{fingerprint}:{mode.value}:{constraints_hash}"


def serialize_goals(goals: tuple[GoalSpec, ...]) -> list[dict[str, object]]:
    return [
        {
            "criterion": g.criterion.value,
            "target_value": g.target_value,
            "weight": g.weight,
            "direction": g.direction.value,
        }
        for g in goals
    ]


def deserialize_goals(raw: object) -> tuple[GoalSpec, ...]:
    items = as_list(raw, "goals")
    result: list[GoalSpec] = []
    for item in items:
        d = as_dict(item, "goal_item")
        result.append(
            GoalSpec(
                criterion=CriterionKey(as_str(d["criterion"], "criterion")),
                target_value=as_float(d["target_value"], "target_value"),
                weight=as_float(d["weight"], "weight"),
                direction=GoalDirection(as_str(d["direction"], "direction")),
            )
        )
    return tuple(result)


def serialize_hard_constraints(hc: HardConstraints) -> dict[str, object]:
    return {
        "max_monthly_cost_rub": hc.max_monthly_cost_rub,
        "min_vcpu": hc.min_vcpu,
        "min_ram_gb": hc.min_ram_gb,
        "min_nvme_gb": hc.min_nvme_gb,
        "max_annual_downtime_min": hc.max_annual_downtime_min,
        "max_latency_ms": hc.max_latency_ms,
        "min_network_gbps": hc.min_network_gbps,
        "min_security_score": hc.min_security_score,
        "is_fz152_required": hc.is_fz152_required,
        "allowed_regions": list(hc.allowed_regions),
        "allowed_providers": list(hc.allowed_providers),
        "min_nodes": hc.min_nodes,
        "max_nodes": hc.max_nodes,
        "is_ha_required": hc.is_ha_required,
        "min_distinct_providers": hc.min_distinct_providers,
    }


def deserialize_hard_constraints(raw: object) -> HardConstraints:
    d = as_dict(raw, "hard_constraints")
    regions = tuple(as_str(x, "allowed_regions") for x in as_list(d.get("allowed_regions", []), "allowed_regions"))
    providers = tuple(
        as_str(x, "allowed_providers") for x in as_list(d.get("allowed_providers", []), "allowed_providers")
    )
    return HardConstraints(
        max_monthly_cost_rub=as_optional_float(d.get("max_monthly_cost_rub"), "max_monthly_cost_rub"),
        min_vcpu=as_optional_int(d.get("min_vcpu"), "min_vcpu"),
        min_ram_gb=as_optional_int(d.get("min_ram_gb"), "min_ram_gb"),
        min_nvme_gb=as_optional_int(d.get("min_nvme_gb"), "min_nvme_gb"),
        max_annual_downtime_min=as_optional_float(d.get("max_annual_downtime_min"), "max_annual_downtime_min"),
        max_latency_ms=as_optional_float(d.get("max_latency_ms"), "max_latency_ms"),
        min_network_gbps=as_optional_float(d.get("min_network_gbps"), "min_network_gbps"),
        min_security_score=as_optional_int(d.get("min_security_score"), "min_security_score"),
        is_fz152_required=as_bool(d.get("is_fz152_required", False), "is_fz152_required"),
        allowed_regions=regions,
        allowed_providers=providers,
        min_nodes=as_int(d.get("min_nodes", 1), "min_nodes"),
        max_nodes=as_int(d.get("max_nodes", 10), "max_nodes"),
        is_ha_required=as_bool(d.get("is_ha_required", False), "is_ha_required"),
        min_distinct_providers=as_int(d.get("min_distinct_providers", 1), "min_distinct_providers"),
    )


def serialize_settings(settings: OptimizationSettings) -> dict[str, object]:
    return {
        "mode": settings.mode.value,
        "normalization": settings.normalization.value,
        "alpha": settings.alpha,
        "is_pareto_restoration_enabled": settings.is_pareto_restoration_enabled,
    }


def deserialize_settings(raw: object) -> OptimizationSettings:
    d = as_dict(raw, "settings")
    return OptimizationSettings(
        mode=OptimizationMode(as_str(d["mode"], "mode")),
        normalization=NormalizationMethod(as_str(d["normalization"], "normalization")),
        alpha=as_float(d["alpha"], "alpha"),
        is_pareto_restoration_enabled=as_bool(
            d.get("is_pareto_restoration_enabled", True),
            "is_pareto_restoration_enabled",
        ),
    )


def serialize_payoff_table(payoff: PayoffTable) -> dict[str, object]:
    return {
        "ideal": {k.value: v for k, v in payoff.ideal.items()},
        "nadir": {k.value: v for k, v in payoff.nadir.items()},
        "matrix": {
            row_k.value: {col_k.value: col_v for col_k, col_v in row_v.items()}
            for row_k, row_v in payoff.matrix.items()
        },
        "warnings": list(payoff.warnings),
    }


def deserialize_payoff_table(raw: object) -> PayoffTable:
    d = as_dict(raw, "payoff_table")
    ideal_raw = as_dict(d["ideal"], "payoff.ideal")
    nadir_raw = as_dict(d["nadir"], "payoff.nadir")
    matrix_raw = as_dict(d.get("matrix", {}), "payoff.matrix")
    warnings = tuple(as_str(w, "payoff.warnings") for w in as_list(d.get("warnings", []), "payoff.warnings"))
    return PayoffTable(
        ideal={CriterionKey(k): as_float(v, f"ideal.{k}") for k, v in ideal_raw.items()},
        nadir={CriterionKey(k): as_float(v, f"nadir.{k}") for k, v in nadir_raw.items()},
        matrix={
            CriterionKey(rk): {CriterionKey(ck): as_float(cv, f"m.{rk}.{ck}") for ck, cv in as_dict(rv, rk).items()}
            for rk, rv in matrix_raw.items()
        },
        warnings=warnings,
    )


def serialize_server_snapshot(server: ServerConfiguration) -> dict[str, object]:
    return {
        "id": str(server.id),
        "provider": server.provider,
        "name": server.name,
        "region": server.region,
        "is_fz152_compliant": server.is_fz152_compliant,
        "is_active": server.is_active,
        "version_number": server.version_number,
        "specs": {
            "monthly_cost_rub": server.specs.monthly_cost_rub,
            "vcpu": server.specs.vcpu,
            "ram_gb": server.specs.ram_gb,
            "nvme_gb": server.specs.nvme_gb,
            "sla_percent": server.specs.sla_percent,
            "latency_ms": server.specs.latency_ms,
            "network_gbps": server.specs.network_gbps,
            "security_score": server.specs.security_score,
        },
    }


def deserialize_server_snapshot(raw: object) -> ServerConfiguration:
    d = as_dict(raw, "server_snapshot")
    sp = as_dict(d["specs"], "server_snapshot.specs")
    return ServerConfiguration(
        id=UUID(as_str(d["id"], "server.id")),
        provider=as_str(d["provider"], "server.provider"),
        name=as_str(d["name"], "server.name"),
        region=as_str(d["region"], "server.region"),
        is_fz152_compliant=as_bool(d["is_fz152_compliant"], "server.is_fz152_compliant"),
        is_active=as_bool(d.get("is_active", True), "server.is_active"),
        version_number=as_int(d.get("version_number", 1), "server.version_number"),
        specs=CriteriaVector(
            monthly_cost_rub=as_float(sp["monthly_cost_rub"], "monthly_cost_rub"),
            vcpu=as_int(sp["vcpu"], "vcpu"),
            ram_gb=as_int(sp["ram_gb"], "ram_gb"),
            nvme_gb=as_int(sp["nvme_gb"], "nvme_gb"),
            sla_percent=as_float(sp["sla_percent"], "sla_percent"),
            latency_ms=as_float(sp["latency_ms"], "latency_ms"),
            network_gbps=as_float(sp["network_gbps"], "network_gbps"),
            security_score=as_int(sp["security_score"], "security_score"),
        ),
    )


def serialize_problem_snapshot(problem: OptimizationProblem) -> dict[str, object]:
    return {
        "goals": serialize_goals(problem.goals),
        "hard_constraints": serialize_hard_constraints(problem.hard_constraints),
        "settings": serialize_settings(problem.settings),
        "catalog": [serialize_server_snapshot(s) for s in problem.catalog],
        "payoff_table": serialize_payoff_table(problem.payoff_table) if problem.payoff_table is not None else None,
        "time_limit_seconds": problem.time_limit_seconds,
        "mip_rel_gap": problem.mip_rel_gap,
    }


def deserialize_problem_snapshot(raw: dict[str, object]) -> OptimizationProblem:
    catalog_raw = as_list(raw["catalog"], "snapshot.catalog")
    payoff_raw = raw.get("payoff_table")
    return OptimizationProblem(
        goals=deserialize_goals(raw["goals"]),
        hard_constraints=deserialize_hard_constraints(raw["hard_constraints"]),
        settings=deserialize_settings(raw["settings"]),
        catalog=tuple(deserialize_server_snapshot(item) for item in catalog_raw),
        payoff_table=deserialize_payoff_table(payoff_raw) if payoff_raw is not None else None,
        time_limit_seconds=as_float(raw.get("time_limit_seconds", 15.0), "time_limit_seconds"),
        mip_rel_gap=as_float(raw.get("mip_rel_gap", 1e-7), "mip_rel_gap"),
    )


def serialize_selected_nodes(nodes: tuple[SelectedNode, ...]) -> list[dict[str, object]]:
    return [
        {
            "server_id": str(n.server_id),
            "server_version": n.server_version,
            "provider": n.provider,
            "name": n.name,
            "region": n.region,
            "count": n.count,
            "unit_cost_rub": n.unit_cost_rub,
        }
        for n in nodes
    ]


def deserialize_selected_nodes(raw: object) -> tuple[SelectedNode, ...]:
    return tuple(
        SelectedNode(
            server_id=UUID(as_str(d["server_id"], "server_id")),
            server_version=as_int(d["server_version"], "server_version"),
            provider=as_str(d["provider"], "provider"),
            name=as_str(d["name"], "name"),
            region=as_str(d["region"], "region"),
            count=as_int(d["count"], "count"),
            unit_cost_rub=as_float(d["unit_cost_rub"], "unit_cost_rub"),
        )
        for d in (as_dict(item, "selected_node") for item in as_list(raw, "selected_nodes"))
    )


def serialize_deviations(deviations: tuple[GoalDeviation, ...]) -> list[dict[str, object]]:
    return [
        {
            "criterion": dev.criterion.value,
            "target_value": dev.target_value,
            "achieved_value": dev.achieved_value,
            "undesirable_deviation": dev.undesirable_deviation,
            "desirable_deviation": dev.desirable_deviation,
            "normalized_weight": dev.normalized_weight,
            "normalization_denominator": dev.normalization_denominator,
            "weighted_deviation": dev.weighted_deviation,
            "is_bottleneck": dev.is_bottleneck,
        }
        for dev in deviations
    ]


def deserialize_deviations(raw: object) -> tuple[GoalDeviation, ...]:
    return tuple(
        GoalDeviation(
            criterion=CriterionKey(as_str(d["criterion"], "criterion")),
            target_value=as_float(d["target_value"], "target_value"),
            achieved_value=as_float(d["achieved_value"], "achieved_value"),
            undesirable_deviation=as_float(d["undesirable_deviation"], "undesirable_deviation"),
            desirable_deviation=as_float(d["desirable_deviation"], "desirable_deviation"),
            normalized_weight=as_float(d["normalized_weight"], "normalized_weight"),
            normalization_denominator=as_float(d["normalization_denominator"], "normalization_denominator"),
            weighted_deviation=as_float(d["weighted_deviation"], "weighted_deviation"),
            is_bottleneck=as_bool(d["is_bottleneck"], "is_bottleneck"),
        )
        for d in (as_dict(item, "deviation") for item in as_list(raw, "deviations"))
    )


def serialize_ranking(ranking: tuple[DiscreteRankingItem, ...]) -> list[dict[str, object]]:
    return [
        {
            "server_id": str(item.server_id),
            "provider": item.provider,
            "name": item.name,
            "region": item.region,
            "lambda_value": item.lambda_value,
            "weighted_sum": item.weighted_sum,
            "monthly_cost_rub": item.monthly_cost_rub,
            "is_pareto_efficient": item.is_pareto_efficient,
            "weighted_deviations": {k.value: v for k, v in item.weighted_deviations.items()},
        }
        for item in ranking
    ]


def deserialize_ranking(raw: object) -> tuple[DiscreteRankingItem, ...]:
    items: list[DiscreteRankingItem] = []
    for item in as_list(raw, "ranking"):
        d = as_dict(item, "ranking_item")
        w_devs = as_dict(d["weighted_deviations"], "weighted_deviations")
        items.append(
            DiscreteRankingItem(
                server_id=UUID(as_str(d["server_id"], "server_id")),
                provider=as_str(d["provider"], "provider"),
                name=as_str(d["name"], "name"),
                region=as_str(d["region"], "region"),
                lambda_value=as_float(d["lambda_value"], "lambda_value"),
                weighted_sum=as_float(d["weighted_sum"], "weighted_sum"),
                monthly_cost_rub=as_float(d["monthly_cost_rub"], "monthly_cost_rub"),
                is_pareto_efficient=as_bool(d["is_pareto_efficient"], "is_pareto_efficient"),
                weighted_deviations={CriterionKey(k): as_float(v, k) for k, v in w_devs.items()},
            )
        )
    return tuple(items)


def serialize_pareto_delta(delta: ParetoDelta) -> dict[str, object]:
    return {
        "phase1_lambda": delta.phase1_lambda,
        "phase2_lambda": delta.phase2_lambda,
        "phase1_weighted_sum": delta.phase1_weighted_sum,
        "phase2_weighted_sum": delta.phase2_weighted_sum,
        "improved_criteria": {k.value: [v[0], v[1]] for k, v in delta.improved_criteria.items()},
    }


def serialize_romero_frontier(points: tuple[RomeroPoint, ...]) -> list[dict[str, object]]:
    return [
        {
            "alpha": p.alpha,
            "lambda_value": p.lambda_value,
            "weighted_sum_avg": p.weighted_sum_avg,
            "total_cost_rub": p.total_cost_rub,
            "total_nodes": p.total_nodes,
        }
        for p in points
    ]


def serialize_weight_sensitivity(
    points: tuple[WeightSensitivityPoint, ...],
    stability_index: float,
) -> dict[str, object]:
    return {
        "stability_index": stability_index,
        "points": [
            {
                "criterion": p.criterion.value,
                "delta_percent": p.delta_percent,
                "lambda_value": p.lambda_value,
                "is_same_cluster": p.is_same_cluster,
                "total_cost_rub": p.total_cost_rub,
            }
            for p in points
        ],
    }


def serialize_method_benchmark(items: tuple[MethodBenchmarkItem, ...]) -> list[dict[str, object]]:
    return [
        {
            "method_name": item.method_name,
            "alpha": item.alpha,
            "lambda_value": item.lambda_value,
            "weighted_sum_avg": item.weighted_sum_avg,
            "total_cost_rub": item.total_cost_rub,
            "total_nodes": item.total_nodes,
            "is_pareto_restored": item.is_pareto_restored,
        }
        for item in items
    ]


def serialize_infeasibility_report(report: InfeasibilityReport) -> dict[str, object]:
    return {
        "is_categorical_empty": report.is_categorical_empty,
        "summary": report.summary,
        "suggestions": [
            {
                "constraint_name": s.constraint_name,
                "current_limit": s.current_limit,
                "suggested_limit": s.suggested_limit,
                "delta": s.delta,
                "unit": s.unit,
                "explanation": s.explanation,
            }
            for s in report.suggestions
        ],
    }
