"""Heavy post-optimization analytics service (Romero frontier, weight sensitivity, 3-method benchmark)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final
from uuid import UUID

from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationStatus
from cloud_dss.domain.ports import AbstractOptimizationEngine
from cloud_dss.domain.ports import OptimizationProblem
from cloud_dss.domain.value_objects import GoalSpec
from cloud_dss.domain.value_objects import MethodBenchmarkItem
from cloud_dss.domain.value_objects import OptimizationSettings
from cloud_dss.domain.value_objects import PayoffTable
from cloud_dss.domain.value_objects import RomeroPoint
from cloud_dss.domain.value_objects import SelectedNode
from cloud_dss.domain.value_objects import WeightSensitivityPoint

DEFAULT_ROMERO_ALPHAS: Final[tuple[float, ...]] = (
    0.0,
    0.1,
    0.2,
    0.3,
    0.4,
    0.5,
    0.6,
    0.7,
    0.8,
    0.9,
    1.0,
)
DEFAULT_SENSITIVITY_DELTA_PERCENT: Final[float] = 20.0


@dataclass(frozen=True, slots=True)
class FullAnalyticsResult:
    """Bundled post-optimization analytics computed asynchronously by the worker."""

    romero_frontier: tuple[RomeroPoint, ...]
    weight_sensitivity: tuple[WeightSensitivityPoint, ...]
    stability_index: float
    method_benchmark: tuple[MethodBenchmarkItem, ...]


def _cluster_signature(nodes: tuple[SelectedNode, ...]) -> frozenset[tuple[UUID, int]]:
    return frozenset((node.server_id, node.count) for node in nodes if node.count > 0)


class SolverAnalyticsService:
    """Computes Romero frontier, +/-20% weight sensitivity, and 3-method benchmark reusing PayoffTable."""

    def __init__(self, engine: AbstractOptimizationEngine) -> None:
        self._engine = engine

    def compute_full_analytics(
        self,
        problem: OptimizationProblem,
        base_selected_nodes: tuple[SelectedNode, ...],
    ) -> FullAnalyticsResult:
        """Compute all heavy analytics while reusing a single cached/precomputed PayoffTable."""
        payoff = self._resolve_payoff_table(problem)
        shared_problem = OptimizationProblem(
            goals=problem.goals,
            hard_constraints=problem.hard_constraints,
            settings=problem.settings,
            catalog=problem.catalog,
            payoff_table=payoff,
            time_limit_seconds=problem.time_limit_seconds,
            mip_rel_gap=problem.mip_rel_gap,
        )
        frontier = self.compute_romero_frontier(shared_problem)
        sensitivity, stability = self.compute_weight_sensitivity(shared_problem, base_selected_nodes)
        benchmark = self.compute_method_benchmark(shared_problem)
        return FullAnalyticsResult(
            romero_frontier=frontier,
            weight_sensitivity=sensitivity,
            stability_index=stability,
            method_benchmark=benchmark,
        )

    def compute_romero_frontier(
        self,
        problem: OptimizationProblem,
        alphas: tuple[float, ...] = DEFAULT_ROMERO_ALPHAS,
    ) -> tuple[RomeroPoint, ...]:
        """Sweep alpha across [0, 1] to build the Extended GP efficiency-equity tradeoff curve."""
        points: list[RomeroPoint] = []
        for alpha in alphas:
            sub_problem = OptimizationProblem(
                goals=problem.goals,
                hard_constraints=problem.hard_constraints,
                settings=OptimizationSettings(
                    mode=problem.settings.mode,
                    normalization=problem.settings.normalization,
                    alpha=alpha,
                    is_pareto_restoration_enabled=(alpha == 0.0),
                ),
                catalog=problem.catalog,
                payoff_table=problem.payoff_table,
                time_limit_seconds=problem.time_limit_seconds,
                mip_rel_gap=problem.mip_rel_gap,
            )
            outcome = self._engine.solve(sub_problem)
            if (
                outcome.status == OptimizationStatus.OPTIMAL
                and outcome.lambda_value is not None
                and outcome.weighted_sum_avg is not None
            ):
                points.append(
                    RomeroPoint(
                        alpha=alpha,
                        lambda_value=outcome.lambda_value,
                        weighted_sum_avg=outcome.weighted_sum_avg,
                        total_cost_rub=outcome.achieved_criteria[CriterionKey.MONTHLY_COST_RUB],
                        total_nodes=sum(n.count for n in outcome.selected_nodes),
                    )
                )
        return tuple(points)

    def compute_weight_sensitivity(
        self,
        problem: OptimizationProblem,
        base_selected_nodes: tuple[SelectedNode, ...],
        delta_percent: float = DEFAULT_SENSITIVITY_DELTA_PERCENT,
    ) -> tuple[tuple[WeightSensitivityPoint, ...], float]:
        """Perturb each criterion weight by -delta% and +delta% to measure cluster stability."""
        base_sig = _cluster_signature(base_selected_nodes)
        points: list[WeightSensitivityPoint] = []
        same_count = 0

        for target_goal in problem.goals:
            for delta in (-delta_percent, delta_percent):
                factor = 1.0 + delta / 100.0
                perturbed_goals = tuple(
                    GoalSpec(
                        criterion=g.criterion,
                        target_value=g.target_value,
                        weight=g.weight * factor if g.criterion == target_goal.criterion else g.weight,
                        direction=g.direction,
                    )
                    for g in problem.goals
                )
                sub_problem = OptimizationProblem(
                    goals=perturbed_goals,
                    hard_constraints=problem.hard_constraints,
                    settings=problem.settings,
                    catalog=problem.catalog,
                    payoff_table=problem.payoff_table,
                    time_limit_seconds=problem.time_limit_seconds,
                    mip_rel_gap=problem.mip_rel_gap,
                )
                outcome = self._engine.solve(sub_problem)
                if outcome.status != OptimizationStatus.OPTIMAL or outcome.lambda_value is None:
                    continue
                is_same = _cluster_signature(outcome.selected_nodes) == base_sig
                if is_same:
                    same_count += 1
                points.append(
                    WeightSensitivityPoint(
                        criterion=target_goal.criterion,
                        delta_percent=delta,
                        lambda_value=outcome.lambda_value,
                        is_same_cluster=is_same,
                        total_cost_rub=outcome.achieved_criteria[CriterionKey.MONTHLY_COST_RUB],
                    )
                )

        stability_index = same_count / len(points) if points else 0.0
        return tuple(points), stability_index

    def compute_method_benchmark(
        self,
        problem: OptimizationProblem,
    ) -> tuple[MethodBenchmarkItem, ...]:
        """Benchmark Chebyshev GP (alpha=0, Pareto-restored), Extended GP (0.5), and Weighted GP (1.0)."""
        configs = (
            ("Chebyshev GP (Pareto-restored)", 0.0, True),
            ("Extended GP (α = 0.5)", 0.5, False),
            ("Weighted GP (α = 1.0)", 1.0, False),
        )
        items: list[MethodBenchmarkItem] = []
        for method_name, alpha, restore in configs:
            sub_problem = OptimizationProblem(
                goals=problem.goals,
                hard_constraints=problem.hard_constraints,
                settings=OptimizationSettings(
                    mode=problem.settings.mode,
                    normalization=problem.settings.normalization,
                    alpha=alpha,
                    is_pareto_restoration_enabled=restore,
                ),
                catalog=problem.catalog,
                payoff_table=problem.payoff_table,
                time_limit_seconds=problem.time_limit_seconds,
                mip_rel_gap=problem.mip_rel_gap,
            )
            outcome = self._engine.solve(sub_problem)
            if (
                outcome.status == OptimizationStatus.OPTIMAL
                and outcome.lambda_value is not None
                and outcome.weighted_sum_avg is not None
            ):
                items.append(
                    MethodBenchmarkItem(
                        method_name=method_name,
                        alpha=alpha,
                        lambda_value=outcome.lambda_value,
                        weighted_sum_avg=outcome.weighted_sum_avg,
                        total_cost_rub=outcome.achieved_criteria[CriterionKey.MONTHLY_COST_RUB],
                        total_nodes=sum(n.count for n in outcome.selected_nodes),
                        is_pareto_restored=outcome.is_pareto_restored,
                    )
                )
        return tuple(items)

    def _resolve_payoff_table(self, problem: OptimizationProblem) -> PayoffTable | None:
        if problem.payoff_table is not None:
            return problem.payoff_table
        if problem.settings.normalization == NormalizationMethod.PAYOFF_TABLE:
            return self._engine.compute_payoff_table(problem)
        return None
