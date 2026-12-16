"""Stateless Pyomo + appsi_highs implementation of Chebyshev & Extended Goal Programming."""

from __future__ import annotations

import math
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from uuid import UUID

import pyomo.environ as pyo
from pyomo.contrib.appsi.base import TerminationCondition
from pyomo.contrib.appsi.solvers.highs import Highs

from cloud_dss.domain.enums import CriterionKey
from cloud_dss.domain.enums import GoalDirection
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationMode
from cloud_dss.domain.enums import OptimizationStatus
from cloud_dss.domain.exceptions import OptimizationError
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.ports import LinearGPOutcome
from cloud_dss.domain.ports import LinearGPProblem
from cloud_dss.domain.ports import OptimizationOutcome
from cloud_dss.domain.ports import OptimizationProblem
from cloud_dss.domain.services.normalization import CRITERION_DIRECTIONS
from cloud_dss.domain.services.normalization import compute_normalization_denominators
from cloud_dss.domain.services.normalization import normalize_weights
from cloud_dss.domain.services.pareto import find_pareto_efficient_ids
from cloud_dss.domain.services.verifier import EvaluatedSolution
from cloud_dss.domain.services.verifier import compute_cluster_criteria
from cloud_dss.domain.services.verifier import evaluate_solution_from_counts
from cloud_dss.domain.value_objects import MAX_CLUSTER_NODES
from cloud_dss.domain.value_objects import MINUTES_PER_YEAR
from cloud_dss.domain.value_objects import DiscreteRankingItem
from cloud_dss.domain.value_objects import HardConstraints
from cloud_dss.domain.value_objects import InfeasibilityReport
from cloud_dss.domain.value_objects import ParetoDelta
from cloud_dss.domain.value_objects import PayoffTable
from cloud_dss.domain.value_objects import RelaxationSuggestion
from cloud_dss.domain.value_objects import SelectedNode

LEX_TOL: Final[float] = 1e-7
PARETO_IMPROVE_TOL: Final[float] = 1e-6
ZERO_TOL: Final[float] = 1e-9
INT_ROUND_TOL: Final[float] = 0.5


@dataclass(frozen=True, slots=True)
class _ModelContext:
    """Internal index maps pairing ASCII Pyomo indices with domain server objects."""

    servers: tuple[ServerConfiguration, ...]
    server_keys: tuple[str, ...]
    key_to_server: dict[str, ServerConfiguration]
    provider_keys: tuple[str, ...]
    provider_to_server_keys: dict[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class _GoalModelSpec:
    """Precomputed weights and denominators injected into Pyomo goal equations."""

    weights: dict[CriterionKey, float]
    denominators: dict[CriterionKey, float]


def _build_context(servers: list[ServerConfiguration]) -> _ModelContext:
    server_keys = tuple(f"s_{idx}" for idx in range(len(servers)))
    key_to_server = dict(zip(server_keys, servers, strict=True))
    providers = sorted({srv.provider for srv in servers})
    provider_keys = tuple(f"p_{idx}" for idx in range(len(providers)))
    provider_name_to_key = dict(zip(providers, provider_keys, strict=True))
    grouped: dict[str, list[str]] = {pk: [] for pk in provider_keys}
    for s_key, srv in key_to_server.items():
        grouped[provider_name_to_key[srv.provider]].append(s_key)
    provider_to_server_keys = {pk: tuple(sks) for pk, sks in grouped.items()}
    return _ModelContext(
        servers=tuple(servers),
        server_keys=server_keys,
        key_to_server=key_to_server,
        provider_keys=provider_keys,
        provider_to_server_keys=provider_to_server_keys,
    )


def _filter_categorical_catalog(
    catalog: tuple[ServerConfiguration, ...],
    hc: HardConstraints,
) -> list[ServerConfiguration]:
    result: list[ServerConfiguration] = []
    for srv in catalog:
        if not srv.is_active:
            continue
        if hc.is_fz152_required and not srv.is_fz152_compliant:
            continue
        if hc.allowed_regions and srv.region not in hc.allowed_regions:
            continue
        if hc.allowed_providers and srv.provider not in hc.allowed_providers:
            continue
        result.append(srv)
    return result


def _filter_feasible_catalog(
    catalog: tuple[ServerConfiguration, ...],
    hc: HardConstraints,
) -> list[ServerConfiguration]:
    categorical = _filter_categorical_catalog(catalog, hc)
    feasible: list[ServerConfiguration] = []
    for srv in categorical:
        if hc.max_latency_ms is not None and srv.specs.latency_ms > hc.max_latency_ms + ZERO_TOL:
            continue
        if (
            hc.max_annual_downtime_min is not None
            and srv.specs.annual_downtime_min > hc.max_annual_downtime_min + ZERO_TOL
        ):
            continue
        if hc.min_security_score is not None and srv.specs.security_score < hc.min_security_score:
            continue
        if hc.max_monthly_cost_rub is not None and srv.specs.monthly_cost_rub > hc.max_monthly_cost_rub + ZERO_TOL:
            continue
        feasible.append(srv)
    return feasible


def _make_solver(time_limit: float, mip_rel_gap: float) -> Highs:
    solver = Highs()
    solver.config.time_limit = time_limit
    solver.config.mip_gap = mip_rel_gap
    solver.config.load_solution = False
    solver.config.stream_solver = False
    return solver


def _solve_and_load(model: pyo.ConcreteModel, time_limit: float, mip_rel_gap: float) -> TerminationCondition:
    solver = _make_solver(time_limit, mip_rel_gap)
    result = solver.solve(model)
    tc: TerminationCondition = result.termination_condition
    if result.best_feasible_objective is not None:
        result.solution_loader.load_vars()
    return tc


def _is_feasible_termination(tc: TerminationCondition) -> bool:
    return tc in (
        TerminationCondition.optimal,
        TerminationCondition.maxTimeLimit,
    )


def _extract_counts(model: pyo.ConcreteModel, ctx: _ModelContext) -> dict[UUID, int]:
    counts: dict[UUID, int] = {}
    for s_key in ctx.server_keys:
        raw_val = pyo.value(model.x[s_key], exception=False)
        if raw_val is None:
            continue
        int_val = round(float(raw_val))
        if int_val > 0:
            counts[ctx.key_to_server[s_key].id] = int_val
    return counts


def _collect_upper_relaxations(
    achieved: dict[CriterionKey, float],
    hc: HardConstraints,
) -> list[RelaxationSuggestion]:
    suggestions: list[RelaxationSuggestion] = []
    specs = (
        ("max_monthly_cost_rub", CriterionKey.MONTHLY_COST_RUB, hc.max_monthly_cost_rub, "₽/мес", "Увеличить бюджет"),
        ("max_latency_ms", CriterionKey.LATENCY_MS, hc.max_latency_ms, "мс", "Увеличить допустимую задержку"),
        (
            "max_annual_downtime_min",
            CriterionKey.ANNUAL_DOWNTIME_MIN,
            hc.max_annual_downtime_min,
            "мин/год",
            "Увеличить допустимый простой",
        ),
    )
    for name, key, limit, unit, label in specs:
        if limit is None:
            continue
        actual = achieved[key]
        if actual <= limit + PARETO_IMPROVE_TOL:
            continue
        if name == "max_monthly_cost_rub":
            suggested = float(math.ceil(actual) + 1)
        elif name == "max_annual_downtime_min":
            suggested = min(MINUTES_PER_YEAR - 0.01, round(actual + 0.01, 4))
        else:
            suggested = round(actual + 0.01, 4)
        suggestions.append(
            RelaxationSuggestion(
                constraint_name=name,
                current_limit=limit,
                suggested_limit=suggested,
                delta=round(suggested - limit, 4),
                unit=unit,
                explanation=f"{label} с {limit:.2f} до {suggested:.2f} {unit}.",
            )
        )
    return suggestions


def _collect_lower_relaxations(
    achieved: dict[CriterionKey, float],
    hc: HardConstraints,
) -> list[RelaxationSuggestion]:
    suggestions: list[RelaxationSuggestion] = []
    specs: tuple[tuple[str, CriterionKey, int | float | None, str, str, bool], ...] = (
        ("min_vcpu", CriterionKey.VCPU, hc.min_vcpu, "ядер", "Снизить минимум vCPU", True),
        ("min_ram_gb", CriterionKey.RAM_GB, hc.min_ram_gb, "ГБ", "Снизить минимум RAM", True),
        ("min_nvme_gb", CriterionKey.NVME_GB, hc.min_nvme_gb, "ГБ", "Снизить минимум NVMe", True),
        ("min_network_gbps", CriterionKey.NETWORK_GBPS, hc.min_network_gbps, "Гбит/с", "Снизить минимум сети", False),
        (
            "min_security_score",
            CriterionKey.SECURITY_SCORE,
            hc.min_security_score,
            "баллов",
            "Снизить минимум безопасности",
            True,
        ),
    )
    for name, key, limit, unit, label, is_int in specs:
        if limit is None:
            continue
        actual = achieved[key]
        if actual >= float(limit) - PARETO_IMPROVE_TOL:
            continue
        suggested = float(math.floor(actual)) if is_int else max(0.0, math.floor(actual * 100.0) / 100.0)
        suggestions.append(
            RelaxationSuggestion(
                constraint_name=name,
                current_limit=float(limit),
                suggested_limit=suggested,
                delta=round(suggested - float(limit), 4),
                unit=unit,
                explanation=f"{label} с {float(limit):.2f} до {suggested:.2f} {unit}.",
            )
        )
    return suggestions


class PyomoChebyshevSolver:
    """Stateless solver implementing Chebyshev GP, 3-phase Pareto restoration, and Extended GP."""

    def solve_linear_gp(self, linear_problem: LinearGPProblem) -> LinearGPOutcome:
        """Solve a continuous linear Chebyshev/Extended GP problem (benchmark verification)."""
        model = pyo.ConcreteModel()
        var_indices = list(range(linear_problem.variable_count))
        goal_indices = list(range(len(linear_problem.goals)))
        model.x = pyo.Var(var_indices, domain=pyo.NonNegativeReals)
        model.n = pyo.Var(goal_indices, domain=pyo.NonNegativeReals)
        model.p = pyo.Var(goal_indices, domain=pyo.NonNegativeReals)
        model.lam = pyo.Var(domain=pyo.NonNegativeReals)

        model.hard_con = pyo.ConstraintList()
        for con in linear_problem.constraints:
            expr = sum(coef * model.x[idx] for idx, coef in enumerate(con.coefficients))
            if con.direction == GoalDirection.LE:
                model.hard_con.add(expr <= con.rhs)
            else:
                model.hard_con.add(expr >= con.rhs)

        raw_w_sum = sum(g.weight for g in linear_problem.goals)
        norm_weights = [g.weight / raw_w_sum for g in linear_problem.goals]
        model.goal_con = pyo.ConstraintList()
        model.minmax_con = pyo.ConstraintList()
        z_terms: list[object] = []
        for idx, goal in enumerate(linear_problem.goals):
            expr = sum(coef * model.x[j] for j, coef in enumerate(goal.coefficients))
            model.goal_con.add(expr + model.n[idx] - model.p[idx] == goal.target_value)
            undesirable = model.p[idx] if goal.direction == GoalDirection.LE else model.n[idx]
            z_expr = norm_weights[idx] * undesirable / goal.normalization_denominator
            model.minmax_con.add(z_expr <= model.lam)
            z_terms.append(z_expr)

        alpha = linear_problem.alpha
        avg_z = pyo.quicksum(z_terms) / len(z_terms)
        model.obj = pyo.Objective(expr=(1.0 - alpha) * model.lam + alpha * avg_z, sense=pyo.minimize)

        tc = _solve_and_load(model, time_limit=15.0, mip_rel_gap=1e-9)
        if tc != TerminationCondition.optimal:
            return LinearGPOutcome(
                status=OptimizationStatus.INFEASIBLE,
                variables=(),
                lambda_value=0.0,
                weighted_sum_avg=0.0,
                weighted_deviations=(),
            )

        x_vals = tuple(float(pyo.value(model.x[j])) for j in var_indices)
        z_vals: list[float] = []
        for idx, goal in enumerate(linear_problem.goals):
            achieved = sum(c * v for c, v in zip(goal.coefficients, x_vals, strict=True))
            if goal.direction == GoalDirection.LE:
                undes = max(0.0, achieved - goal.target_value)
            else:
                undes = max(0.0, goal.target_value - achieved)
            z_vals.append(norm_weights[idx] * undes / goal.normalization_denominator)

        return LinearGPOutcome(
            status=OptimizationStatus.OPTIMAL,
            variables=x_vals,
            lambda_value=max(z_vals),
            weighted_sum_avg=sum(z_vals) / len(z_vals),
            weighted_deviations=tuple(z_vals),
        )

    def compute_payoff_table(self, problem: OptimizationProblem) -> PayoffTable:
        """Compute lexicographically cleaned Payoff Table (Ideal and Nadir vectors)."""
        feasible = _filter_feasible_catalog(problem.catalog, problem.hard_constraints)
        if not feasible:
            raise OptimizationError("No feasible servers available to build Payoff Table")
        if problem.settings.mode == OptimizationMode.DISCRETE_SELECTION:
            return self._compute_discrete_payoff_table(feasible, problem.hard_constraints)
        return self._compute_cluster_payoff_table(feasible, problem)

    def solve(self, problem: OptimizationProblem) -> OptimizationOutcome:
        """Solve Chebyshev or Extended GP for Discrete Selection or Cluster Synthesis."""
        started = time.perf_counter()
        feasible = _filter_feasible_catalog(problem.catalog, problem.hard_constraints)
        distinct_providers = {srv.provider for srv in feasible}
        if not feasible or len(distinct_providers) < problem.hard_constraints.min_distinct_providers:
            return self._infeasible_outcome(started, payoff_table=problem.payoff_table)

        payoff_table = problem.payoff_table
        if problem.settings.normalization == NormalizationMethod.PAYOFF_TABLE and payoff_table is None:
            try:
                payoff_table = self.compute_payoff_table(problem)
            except OptimizationError:
                return self._infeasible_outcome(started, payoff_table=None)

        denominators, warnings = compute_normalization_denominators(
            goals=problem.goals,
            settings=problem.settings,
            constraints=problem.hard_constraints,
            catalog_vectors=[s.specs for s in feasible],
            payoff_table=payoff_table,
        )
        goal_spec = _GoalModelSpec(weights=normalize_weights(problem.goals), denominators=denominators)
        ctx = _build_context(feasible)

        primary_counts, primary_tc = self._solve_primary_milp(problem, ctx, goal_spec)
        if not primary_counts or not _is_feasible_termination(primary_tc):
            return self._infeasible_outcome(started, payoff_table=payoff_table, warnings=warnings)

        lp_relax_lambda = self._solve_phase1_lp_relaxation(problem, ctx, goal_spec)

        final_counts = primary_counts
        is_pareto_restored = False
        pareto_delta: ParetoDelta | None = None
        should_restore = (
            problem.settings.alpha <= ZERO_TOL
            and problem.settings.is_pareto_restoration_enabled
            and primary_tc == TerminationCondition.optimal
        )
        if should_restore:
            final_counts, is_pareto_restored, pareto_delta = self.restore_pareto_from_phase1(
                problem=problem,
                feasible_catalog=feasible,
                phase1_counts=primary_counts,
                denominators=denominators,
            )

        catalog_by_id = {srv.id: srv for srv in feasible}
        evaluated = evaluate_solution_from_counts(final_counts, catalog_by_id, problem.goals, denominators)
        integrality_gap = self._compute_integrality_gap(evaluated.lambda_value, lp_relax_lambda)
        ranking = self._build_discrete_ranking(problem, feasible, denominators)
        selected_nodes = self._build_selected_nodes(final_counts, catalog_by_id)
        status = (
            OptimizationStatus.OPTIMAL if primary_tc == TerminationCondition.optimal else OptimizationStatus.TIME_LIMIT
        )
        elapsed_ms = (time.perf_counter() - started) * 1000.0

        return OptimizationOutcome(
            status=status,
            selected_nodes=selected_nodes,
            achieved_criteria=evaluated.achieved_criteria,
            deviations=evaluated.deviations,
            lambda_value=evaluated.lambda_value,
            weighted_sum_avg=evaluated.weighted_sum_avg,
            lp_relaxation_lambda=lp_relax_lambda,
            integrality_gap=integrality_gap,
            is_pareto_restored=is_pareto_restored,
            pareto_delta=pareto_delta,
            ranking=ranking,
            payoff_table=payoff_table,
            warnings=warnings,
            solve_time_ms=elapsed_ms,
        )

    def restore_pareto_from_phase1(
        self,
        problem: OptimizationProblem,
        feasible_catalog: list[ServerConfiguration],
        phase1_counts: dict[UUID, int],
        denominators: dict[CriterionKey, float],
    ) -> tuple[dict[UUID, int], bool, ParetoDelta | None]:
        """Run Phase 2a (GP-efficiency) and Phase 2b (objective-space Pareto restoration)."""
        catalog_by_id = {srv.id: srv for srv in feasible_catalog}
        eval1 = evaluate_solution_from_counts(phase1_counts, catalog_by_id, problem.goals, denominators)
        ctx = _build_context(feasible_catalog)
        goal_spec = _GoalModelSpec(weights=normalize_weights(problem.goals), denominators=denominators)

        phase2a_counts = self._solve_phase2a(problem, ctx, goal_spec, eval1.lambda_value)
        if not phase2a_counts:
            return phase1_counts, False, None
        eval2a = evaluate_solution_from_counts(phase2a_counts, catalog_by_id, problem.goals, denominators)

        phase2b_counts = self._solve_phase2b(problem, ctx, goal_spec, eval2a)
        candidate_counts = phase2b_counts if phase2b_counts else phase2a_counts
        eval2b = evaluate_solution_from_counts(candidate_counts, catalog_by_id, problem.goals, denominators)

        if eval2b.lambda_value > eval1.lambda_value + PARETO_IMPROVE_TOL:
            return phase1_counts, False, None

        delta = self._compute_pareto_delta(eval1, eval2b)
        if delta is None:
            return phase1_counts, False, None
        return candidate_counts, True, delta

    def export_lp_model(self, problem: OptimizationProblem) -> str:
        """Export the safe ASCII-indexed MILP formulation in standard CPLEX LP format."""
        feasible = _filter_feasible_catalog(problem.catalog, problem.hard_constraints)
        if not feasible:
            raise OptimizationError("Cannot export LP model for an empty feasible catalog")

        payoff_table = problem.payoff_table
        if problem.settings.normalization == NormalizationMethod.PAYOFF_TABLE and payoff_table is None:
            payoff_table = self.compute_payoff_table(problem)

        denominators, _ = compute_normalization_denominators(
            goals=problem.goals,
            settings=problem.settings,
            constraints=problem.hard_constraints,
            catalog_vectors=[s.specs for s in feasible],
            payoff_table=payoff_table,
        )
        goal_spec = _GoalModelSpec(weights=normalize_weights(problem.goals), denominators=denominators)
        ctx = _build_context(feasible)
        model = self._build_gp_model(problem, ctx, goal_spec, is_relaxed=False)
        self._set_extended_gp_objective(model, problem.settings.alpha, goal_spec)

        with tempfile.TemporaryDirectory() as tmpdir:
            lp_path = Path(tmpdir) / "model.lp"
            model.write(str(lp_path), format="lp", io_options={"symbolic_solver_labels": True})
            return lp_path.read_text(encoding="utf-8")

    def compute_elastic_relaxation(self, problem: OptimizationProblem) -> InfeasibilityReport:
        """Compute Phase-0 elastic feasibility relaxation without budget-clamping Big-M."""
        categorical = _filter_categorical_catalog(problem.catalog, problem.hard_constraints)
        if not categorical:
            return InfeasibilityReport(
                is_categorical_empty=True,
                summary=(
                    "Ни один активный сервер каталога не удовлетворяет категориальным фильтрам "
                    "(ФЗ-152, разрешённые регионы или провайдеры)."
                ),
                suggestions=(),
            )

        ctx = _build_context(categorical)
        model = self._build_elastic_model(problem, ctx)
        tc = _solve_and_load(model, problem.time_limit_seconds, problem.mip_rel_gap)
        if not _is_feasible_termination(tc):
            return InfeasibilityReport(
                is_categorical_empty=False,
                summary="Не удалось найти упругую релаксацию в пределах допустимых границ модели.",
                suggestions=(),
            )

        counts = _extract_counts(model, ctx)
        if not counts:
            return InfeasibilityReport(
                is_categorical_empty=False,
                summary="Упругая модель не выбрала ни одной конфигурации.",
                suggestions=(),
            )
        catalog_by_id = {srv.id: srv for srv in categorical}
        achieved = compute_cluster_criteria(counts, catalog_by_id)
        suggestions = self._build_relaxation_suggestions(counts, catalog_by_id, achieved, problem.hard_constraints)
        summary = (
            f"Найдено минимальное ослабление по {len(suggestions)} ограничению(ям) для восстановления совместности."
            if suggestions
            else "Задача уже совместна на текущем каталоге."
        )
        return InfeasibilityReport(
            is_categorical_empty=False,
            summary=summary,
            suggestions=suggestions,
        )

    def _build_elastic_model(self, problem: OptimizationProblem, ctx: _ModelContext) -> pyo.ConcreteModel:
        model = pyo.ConcreteModel()
        hc = problem.hard_constraints
        is_discrete = problem.settings.mode == OptimizationMode.DISCRETE_SELECTION
        x_domain = pyo.Binary if is_discrete else pyo.NonNegativeIntegers

        model.x = pyo.Var(ctx.server_keys, domain=x_domain)
        model.y = pyo.Var(ctx.server_keys, domain=pyo.Binary)
        model.zp = pyo.Var(ctx.provider_keys, domain=pyo.Binary)

        model.cluster_con = pyo.ConstraintList()
        slack_terms: list[object] = []
        if is_discrete:
            for s_key in ctx.server_keys:
                model.cluster_con.add(model.x[s_key] <= 1.0)
                model.cluster_con.add(model.y[s_key] == model.x[s_key])
            model.cluster_con.add(sum(model.x[s_key] for s_key in ctx.server_keys) == 1.0)
        else:
            # В Phase-0 не режем Big-M по бюджету, иначе при слишком малом бюджете
            # все сервера получат верхнюю границу 0 и упругая модель тоже станет несовместной
            for s_key in ctx.server_keys:
                model.cluster_con.add(model.x[s_key] >= model.y[s_key])
                model.cluster_con.add(model.x[s_key] <= MAX_CLUSTER_NODES * model.y[s_key])
            total_nodes = sum(model.x[s_key] for s_key in ctx.server_keys)
            model.e_nodes = pyo.Var(domain=pyo.NonNegativeReals)
            model.cluster_con.add(total_nodes >= hc.min_nodes)
            model.cluster_con.add(total_nodes <= hc.max_nodes + model.e_nodes)
            model.cluster_con.add(total_nodes <= MAX_CLUSTER_NODES)
            slack_terms.append(model.e_nodes / max(float(hc.max_nodes), 1.0))

        # Считаем число задействованных провайдеров и допускаем ослабление через e_prov
        for p_key in ctx.provider_keys:
            s_keys = ctx.provider_to_server_keys[p_key]
            model.cluster_con.add(model.zp[p_key] <= sum(model.y[s_key] for s_key in s_keys))
        model.e_prov = pyo.Var(domain=pyo.NonNegativeReals)
        model.cluster_con.add(
            sum(model.zp[p_key] for p_key in ctx.provider_keys) >= hc.min_distinct_providers - model.e_prov
        )
        slack_terms.append(model.e_prov / max(float(hc.min_distinct_providers), 1.0))

        self._add_criterion_expressions(model, ctx)
        self._add_elastic_numeric_constraints(model, hc, slack_terms)
        # Минимизируем сумму относительных нарушений всех числовых ограничений
        model.obj = pyo.Objective(expr=pyo.quicksum(slack_terms), sense=pyo.minimize)
        return model

    def _add_elastic_numeric_constraints(
        self,
        model: pyo.ConcreteModel,
        hc: HardConstraints,
        slack_terms: list[object],
    ) -> None:
        model.elastic_con = pyo.ConstraintList()
        upper_specs = (
            ("budget", CriterionKey.MONTHLY_COST_RUB, hc.max_monthly_cost_rub),
            ("downtime", CriterionKey.ANNUAL_DOWNTIME_MIN, hc.max_annual_downtime_min),
            ("latency", CriterionKey.LATENCY_MS, hc.max_latency_ms),
        )
        for name, key, limit in upper_specs:
            if limit is not None:
                slack_var = pyo.Var(domain=pyo.NonNegativeReals)
                setattr(model, f"e_{name}", slack_var)
                model.elastic_con.add(model.crit_expr[key] <= limit + slack_var)
                slack_terms.append(slack_var / max(limit, 1.0))

        lower_specs: tuple[tuple[str, CriterionKey, int | float | None], ...] = (
            ("vcpu", CriterionKey.VCPU, hc.min_vcpu),
            ("ram", CriterionKey.RAM_GB, hc.min_ram_gb),
            ("nvme", CriterionKey.NVME_GB, hc.min_nvme_gb),
            ("net", CriterionKey.NETWORK_GBPS, hc.min_network_gbps),
            ("sec", CriterionKey.SECURITY_SCORE, hc.min_security_score),
        )
        for name, key, limit in lower_specs:
            if limit is not None:
                slack_var = pyo.Var(domain=pyo.NonNegativeReals)
                setattr(model, f"e_{name}", slack_var)
                model.elastic_con.add(model.crit_expr[key] >= float(limit) - slack_var)
                slack_terms.append(slack_var / max(float(limit), 1.0))

    @staticmethod
    def _build_relaxation_suggestions(
        counts: dict[UUID, int],
        catalog_by_id: dict[UUID, ServerConfiguration],
        achieved: dict[CriterionKey, float],
        hc: HardConstraints,
    ) -> tuple[RelaxationSuggestion, ...]:
        suggestions: list[RelaxationSuggestion] = []
        total_nodes = sum(counts.values())
        if total_nodes > hc.max_nodes:
            suggestions.append(
                RelaxationSuggestion(
                    constraint_name="max_nodes",
                    current_limit=float(hc.max_nodes),
                    suggested_limit=float(total_nodes),
                    delta=float(total_nodes - hc.max_nodes),
                    unit="нод",
                    explanation=f"Увеличить максимум нод с {hc.max_nodes} до {total_nodes}.",
                )
            )
        distinct_prov = len({catalog_by_id[sid].provider for sid in counts})
        if distinct_prov < hc.min_distinct_providers:
            suggestions.append(
                RelaxationSuggestion(
                    constraint_name="min_distinct_providers",
                    current_limit=float(hc.min_distinct_providers),
                    suggested_limit=float(distinct_prov),
                    delta=float(distinct_prov - hc.min_distinct_providers),
                    unit="провайдеров",
                    explanation=f"Снизить минимум провайдеров с {hc.min_distinct_providers} до {distinct_prov}.",
                )
            )
        suggestions.extend(_collect_upper_relaxations(achieved, hc))
        suggestions.extend(_collect_lower_relaxations(achieved, hc))
        return tuple(suggestions)

    def _build_base_model(
        self,
        problem: OptimizationProblem,
        ctx: _ModelContext,
        is_relaxed: bool,
    ) -> pyo.ConcreteModel:
        model = pyo.ConcreteModel()
        hc = problem.hard_constraints
        is_discrete = problem.settings.mode == OptimizationMode.DISCRETE_SELECTION
        x_domain = pyo.NonNegativeReals if is_relaxed else (pyo.Binary if is_discrete else pyo.NonNegativeIntegers)
        y_domain = pyo.UnitInterval if is_relaxed else pyo.Binary

        model.x = pyo.Var(ctx.server_keys, domain=x_domain)
        model.y = pyo.Var(ctx.server_keys, domain=y_domain)
        model.zp = pyo.Var(ctx.provider_keys, domain=y_domain)

        self._add_cluster_constraints(model, ctx, hc, is_discrete)
        self._add_criterion_expressions(model, ctx)
        self._add_hard_limit_constraints(model, hc)
        return model

    def _add_cluster_constraints(
        self,
        model: pyo.ConcreteModel,
        ctx: _ModelContext,
        hc: HardConstraints,
        is_discrete: bool,
    ) -> None:
        model.cluster_con = pyo.ConstraintList()
        if is_discrete:
            # Режим выбора одного сервера: сумма x_i равна 1, флаг y_i совпадает с x_i
            for s_key in ctx.server_keys:
                model.cluster_con.add(model.x[s_key] <= 1.0)
                model.cluster_con.add(model.y[s_key] == model.x[s_key])
            model.cluster_con.add(sum(model.x[s_key] for s_key in ctx.server_keys) == 1.0)
        else:
            # Режим синтеза кластера: связываем число штук x_i и бинарный флаг y_i через Big-M
            for s_key in ctx.server_keys:
                srv = ctx.key_to_server[s_key]
                big_m = hc.max_nodes
                if hc.max_monthly_cost_rub is not None:
                    big_m = min(big_m, math.floor(hc.max_monthly_cost_rub / srv.specs.monthly_cost_rub))
                model.cluster_con.add(model.x[s_key] >= model.y[s_key])
                model.cluster_con.add(model.x[s_key] <= big_m * model.y[s_key])
                if big_m == 0:
                    model.cluster_con.add(model.y[s_key] == 0.0)
            total_nodes = sum(model.x[s_key] for s_key in ctx.server_keys)
            model.cluster_con.add(total_nodes >= hc.min_nodes)
            model.cluster_con.add(total_nodes <= hc.max_nodes)

        # Ограничение мультиоблачности: провайдер засчитывается, только если взят хотя бы один его сервер
        for p_key in ctx.provider_keys:
            s_keys = ctx.provider_to_server_keys[p_key]
            model.cluster_con.add(model.zp[p_key] <= sum(model.y[s_key] for s_key in s_keys))
        model.cluster_con.add(sum(model.zp[p_key] for p_key in ctx.provider_keys) >= hc.min_distinct_providers)

    def _add_criterion_expressions(self, model: pyo.ConcreteModel, ctx: _ModelContext) -> None:
        lat_max = max(srv.specs.latency_ms for srv in ctx.servers)
        down_max = max(srv.specs.annual_downtime_min for srv in ctx.servers)
        sec_min = min(float(srv.specs.security_score) for srv in ctx.servers)
        sec_max = max(float(srv.specs.security_score) for srv in ctx.servers)

        # Вспомогательные переменные для трех неаддитивных критериев (max задержки/простоя и min ИБ)
        model.lat_cluster = pyo.Var(bounds=(0.0, lat_max))
        model.down_cluster = pyo.Var(bounds=(0.0, down_max))
        model.sec_cluster = pyo.Var(bounds=(sec_min, sec_max))

        # Линеаризация max и min через бинарный флаг y_i (при y_i = 0 неравенство не ограничивает кластер)
        model.nonadd_con = pyo.ConstraintList()
        for s_key in ctx.server_keys:
            srv = ctx.key_to_server[s_key]
            model.nonadd_con.add(model.lat_cluster >= srv.specs.latency_ms * model.y[s_key])
            model.nonadd_con.add(model.down_cluster >= srv.specs.annual_downtime_min * model.y[s_key])
            sec_gap = sec_max - float(srv.specs.security_score)
            model.nonadd_con.add(
                model.sec_cluster <= float(srv.specs.security_score) + sec_gap * (1.0 - model.y[s_key])
            )

        # Собираем выражения всех 8 критериев: 5 суммируемых и 3 неаддитивных
        model.crit_expr = {
            CriterionKey.MONTHLY_COST_RUB: sum(
                ctx.key_to_server[s].specs.monthly_cost_rub * model.x[s] for s in ctx.server_keys
            ),
            CriterionKey.VCPU: sum(float(ctx.key_to_server[s].specs.vcpu) * model.x[s] for s in ctx.server_keys),
            CriterionKey.RAM_GB: sum(float(ctx.key_to_server[s].specs.ram_gb) * model.x[s] for s in ctx.server_keys),
            CriterionKey.NVME_GB: sum(float(ctx.key_to_server[s].specs.nvme_gb) * model.x[s] for s in ctx.server_keys),
            CriterionKey.ANNUAL_DOWNTIME_MIN: model.down_cluster,
            CriterionKey.LATENCY_MS: model.lat_cluster,
            CriterionKey.NETWORK_GBPS: sum(
                ctx.key_to_server[s].specs.network_gbps * model.x[s] for s in ctx.server_keys
            ),
            CriterionKey.SECURITY_SCORE: model.sec_cluster,
        }

    def _add_hard_limit_constraints(self, model: pyo.ConcreteModel, hc: HardConstraints) -> None:
        model.hard_limits = pyo.ConstraintList()
        upper_limits = (
            (CriterionKey.MONTHLY_COST_RUB, hc.max_monthly_cost_rub),
            (CriterionKey.ANNUAL_DOWNTIME_MIN, hc.max_annual_downtime_min),
            (CriterionKey.LATENCY_MS, hc.max_latency_ms),
        )
        for key, limit in upper_limits:
            if limit is not None:
                model.hard_limits.add(model.crit_expr[key] <= limit)

        lower_limits: tuple[tuple[CriterionKey, int | float | None], ...] = (
            (CriterionKey.VCPU, hc.min_vcpu),
            (CriterionKey.RAM_GB, hc.min_ram_gb),
            (CriterionKey.NVME_GB, hc.min_nvme_gb),
            (CriterionKey.NETWORK_GBPS, hc.min_network_gbps),
            (CriterionKey.SECURITY_SCORE, hc.min_security_score),
        )
        for key, limit in lower_limits:
            if limit is not None:
                model.hard_limits.add(model.crit_expr[key] >= float(limit))

    def _build_gp_model(
        self,
        problem: OptimizationProblem,
        ctx: _ModelContext,
        goal_spec: _GoalModelSpec,
        is_relaxed: bool,
    ) -> pyo.ConcreteModel:
        model = self._build_base_model(problem, ctx, is_relaxed=is_relaxed)
        crit_names = [key.value for key in CriterionKey]
        # Переменные отклонений (недобор dev_n, перебор dev_p) и потолок максимального штрафа lambda
        model.dev_n = pyo.Var(crit_names, domain=pyo.NonNegativeReals)
        model.dev_p = pyo.Var(crit_names, domain=pyo.NonNegativeReals)
        model.lam = pyo.Var(domain=pyo.NonNegativeReals)

        model.goal_con = pyo.ConstraintList()
        model.minmax_con = pyo.ConstraintList()
        model.z_expr = {}
        model.r_expr = {}
        for goal in problem.goals:
            c_name = goal.criterion.value
            # Балансовое уравнение цели: факт + недобор - перебор == целевое значение
            model.goal_con.add(
                model.crit_expr[goal.criterion] + model.dev_n[c_name] - model.dev_p[c_name] == goal.target_value
            )
            # Для критериев "<=" штрафуем перебор, для ">=" штрафуем недобор
            if goal.direction == GoalDirection.LE:
                undesirable = model.dev_p[c_name]
                desirable = model.dev_n[c_name]
            else:
                undesirable = model.dev_n[c_name]
                desirable = model.dev_p[c_name]
            # Нормированный взвешенный штраф z_k и полезное перевыполнение r_k
            scale = goal_spec.weights[goal.criterion] / goal_spec.denominators[goal.criterion]
            z_k = scale * undesirable
            r_k = scale * desirable
            model.z_expr[goal.criterion] = z_k
            model.r_expr[goal.criterion] = r_k
            # Чебышевское ограничение: каждый штраф не превышает общий потолок lambda
            model.minmax_con.add(z_k <= model.lam)
        return model

    @staticmethod
    def _set_extended_gp_objective(
        model: pyo.ConcreteModel,
        alpha: float,
        goal_spec: _GoalModelSpec,
    ) -> None:
        m = float(len(goal_spec.weights))
        avg_z = sum(model.z_expr[key] for key in CriterionKey) / m
        # Целевая функция Extended GP: при alpha=0 чистый Чебышев, при alpha=1 взвешенная сумма
        model.obj = pyo.Objective(expr=(1.0 - alpha) * model.lam + alpha * avg_z, sense=pyo.minimize)

    def _solve_primary_milp(
        self,
        problem: OptimizationProblem,
        ctx: _ModelContext,
        goal_spec: _GoalModelSpec,
    ) -> tuple[dict[UUID, int], TerminationCondition]:
        model = self._build_gp_model(problem, ctx, goal_spec, is_relaxed=False)
        self._set_extended_gp_objective(model, problem.settings.alpha, goal_spec)
        tc = _solve_and_load(model, problem.time_limit_seconds, problem.mip_rel_gap)
        if not _is_feasible_termination(tc):
            return {}, tc
        return _extract_counts(model, ctx), tc

    def _solve_phase1_lp_relaxation(
        self,
        problem: OptimizationProblem,
        ctx: _ModelContext,
        goal_spec: _GoalModelSpec,
    ) -> float | None:
        model = self._build_gp_model(problem, ctx, goal_spec, is_relaxed=True)
        model.obj = pyo.Objective(expr=model.lam, sense=pyo.minimize)
        tc = _solve_and_load(model, problem.time_limit_seconds, problem.mip_rel_gap)
        if tc != TerminationCondition.optimal:
            return None
        val = pyo.value(model.lam, exception=False)
        return max(0.0, float(val)) if val is not None else None

    def _solve_phase2a(
        self,
        problem: OptimizationProblem,
        ctx: _ModelContext,
        goal_spec: _GoalModelSpec,
        lambda_star: float,
    ) -> dict[UUID, int]:
        model = self._build_gp_model(problem, ctx, goal_spec, is_relaxed=False)
        # Фаза 2a: фиксируем найденный потолок lambda и минимизируем сумму всех остальных штрафов
        model.phase2a_cap = pyo.Constraint(expr=model.lam <= lambda_star + LEX_TOL)
        model.obj = pyo.Objective(
            expr=sum(model.z_expr[key] for key in CriterionKey),
            sense=pyo.minimize,
        )
        tc = _solve_and_load(model, problem.time_limit_seconds, problem.mip_rel_gap)
        return _extract_counts(model, ctx) if _is_feasible_termination(tc) else {}

    def _solve_phase2b(
        self,
        problem: OptimizationProblem,
        ctx: _ModelContext,
        goal_spec: _GoalModelSpec,
        eval2a: EvaluatedSolution,
    ) -> dict[UUID, int]:
        model = self._build_gp_model(problem, ctx, goal_spec, is_relaxed=False)
        model.phase2b_con = pyo.ConstraintList()
        model.phase2b_con.add(model.lam <= eval2a.lambda_value + LEX_TOL)
        dev_by_key = {dev.criterion: dev for dev in eval2a.deviations}
        for key in CriterionKey:
            # Не даем ухудшить ни один персональный штраф z_k после Фазы 2a
            z_cap = dev_by_key[key].weighted_deviation
            model.phase2b_con.add(model.z_expr[key] <= z_cap + LEX_TOL)
            if z_cap > LEX_TOL:
                # Если цель не достигнута, обнуляем желательное отклонение
                desirable_var = (
                    model.dev_n[key.value] if CRITERION_DIRECTIONS[key] == GoalDirection.LE else model.dev_p[key.value]
                )
                model.phase2b_con.add(desirable_var == 0.0)
        # Фаза 2b: максимизируем сумму (r_k - 2 * z_k). Штраф -2 * z_k не дает решателю
        # одновременно раздувать dev_n и dev_p и прижимает вспомогательные переменные к факту
        model.obj = pyo.Objective(
            expr=sum(model.r_expr[key] - 2.0 * model.z_expr[key] for key in CriterionKey),
            sense=pyo.maximize,
        )
        tc = _solve_and_load(model, problem.time_limit_seconds, problem.mip_rel_gap)
        return _extract_counts(model, ctx) if _is_feasible_termination(tc) else {}

    def _compute_discrete_payoff_table(
        self,
        feasible: list[ServerConfiguration],
        hc: HardConstraints,
    ) -> PayoffTable:
        eligible = [srv for srv in feasible if self._server_meets_discrete_limits(srv, hc)]
        if not eligible:
            raise OptimizationError("No single server satisfies discrete hard constraints")
        scales = self._compute_catalog_scales(eligible, node_scale=1.0)
        matrix: dict[CriterionKey, dict[CriterionKey, float]] = {}
        for primary_key in CriterionKey:
            is_min = CRITERION_DIRECTIONS[primary_key] == GoalDirection.LE
            best_val = (
                min(s.specs.get_value(primary_key) for s in eligible)
                if is_min
                else max(s.specs.get_value(primary_key) for s in eligible)
            )
            tied = [
                s
                for s in eligible
                if abs(s.specs.get_value(primary_key) - best_val) <= LEX_TOL * max(1.0, abs(best_val))
            ]
            chosen = min(
                tied, key=lambda s: self._secondary_scalar_score(s.specs.as_criteria_dict(), primary_key, scales)
            )
            matrix[primary_key] = chosen.specs.as_criteria_dict()
        return self._assemble_payoff_table(matrix)

    def _compute_cluster_payoff_table(
        self,
        feasible: list[ServerConfiguration],
        problem: OptimizationProblem,
    ) -> PayoffTable:
        ctx = _build_context(feasible)
        catalog_by_id = {srv.id: srv for srv in feasible}
        scales = self._compute_catalog_scales(feasible, node_scale=float(problem.hard_constraints.max_nodes))
        matrix: dict[CriterionKey, dict[CriterionKey, float]] = {}

        for primary_key in CriterionKey:
            is_min = CRITERION_DIRECTIONS[primary_key] == GoalDirection.LE
            # Шаг 1: ищем идеальное значение для текущего критерия
            model1 = self._build_base_model(problem, ctx, is_relaxed=False)
            model1.obj = pyo.Objective(
                expr=model1.crit_expr[primary_key],
                sense=pyo.minimize if is_min else pyo.maximize,
            )
            tc1 = _solve_and_load(model1, problem.time_limit_seconds, problem.mip_rel_gap)
            if not _is_feasible_termination(tc1):
                raise OptimizationError(f"Payoff step 1 infeasible for {primary_key.value}")
            counts1 = _extract_counts(model1, ctx)
            ideal_val = compute_cluster_criteria(counts1, catalog_by_id)[primary_key]

            # Шаг 2 (лексикографическая очистка): фиксируем идеал и улучшаем сумму остальных 7 критериев,
            # чтобы случайный альтернативный оптимум не испортил nadir-точку
            model2 = self._build_base_model(problem, ctx, is_relaxed=False)
            tol = LEX_TOL * max(1.0, abs(ideal_val))
            if is_min:
                model2.lex_fix = pyo.Constraint(expr=model2.crit_expr[primary_key] <= ideal_val + tol)
            else:
                model2.lex_fix = pyo.Constraint(expr=model2.crit_expr[primary_key] >= ideal_val - tol)
            secondary_expr = self._build_secondary_pyomo_expr(model2, primary_key, scales)
            model2.obj = pyo.Objective(expr=secondary_expr, sense=pyo.minimize)
            tc2 = _solve_and_load(model2, problem.time_limit_seconds, problem.mip_rel_gap)
            chosen_counts = _extract_counts(model2, ctx) if _is_feasible_termination(tc2) else counts1
            matrix[primary_key] = compute_cluster_criteria(chosen_counts, catalog_by_id)

        return self._assemble_payoff_table(matrix)

    @staticmethod
    def _assemble_payoff_table(matrix: dict[CriterionKey, dict[CriterionKey, float]]) -> PayoffTable:
        ideal: dict[CriterionKey, float] = {}
        nadir: dict[CriterionKey, float] = {}
        for col in CriterionKey:
            col_vals = [row[col] for row in matrix.values()]
            if CRITERION_DIRECTIONS[col] == GoalDirection.LE:
                ideal[col] = min(col_vals)
                nadir[col] = max(col_vals)
            else:
                ideal[col] = max(col_vals)
                nadir[col] = min(col_vals)
        return PayoffTable(ideal=ideal, nadir=nadir, matrix=matrix)

    @staticmethod
    def _compute_catalog_scales(servers: list[ServerConfiguration], node_scale: float) -> dict[CriterionKey, float]:
        scales: dict[CriterionKey, float] = {}
        for key in CriterionKey:
            vals = [s.specs.get_value(key) for s in servers]
            span = max(vals) - min(vals)
            base = span if span > ZERO_TOL else max(max(vals), 1.0)
            is_non_additive = key in (
                CriterionKey.ANNUAL_DOWNTIME_MIN,
                CriterionKey.LATENCY_MS,
                CriterionKey.SECURITY_SCORE,
            )
            scales[key] = base if is_non_additive else base * max(1.0, node_scale)
        return scales

    @staticmethod
    def _secondary_scalar_score(
        values: dict[CriterionKey, float],
        primary_key: CriterionKey,
        scales: dict[CriterionKey, float],
    ) -> float:
        score = 0.0
        for key in CriterionKey:
            if key == primary_key:
                continue
            sign = 1.0 if CRITERION_DIRECTIONS[key] == GoalDirection.LE else -1.0
            score += sign * values[key] / scales[key]
        return score

    @staticmethod
    def _build_secondary_pyomo_expr(
        model: pyo.ConcreteModel,
        primary_key: CriterionKey,
        scales: dict[CriterionKey, float],
    ) -> object:
        terms = []
        for key in CriterionKey:
            if key == primary_key:
                continue
            sign = 1.0 if CRITERION_DIRECTIONS[key] == GoalDirection.LE else -1.0
            terms.append(sign * model.crit_expr[key] / scales[key])
        return pyo.quicksum(terms)

    @staticmethod
    def _server_meets_discrete_limits(srv: ServerConfiguration, hc: HardConstraints) -> bool:
        if hc.min_vcpu is not None and srv.specs.vcpu < hc.min_vcpu:
            return False
        if hc.min_ram_gb is not None and srv.specs.ram_gb < hc.min_ram_gb:
            return False
        if hc.min_nvme_gb is not None and srv.specs.nvme_gb < hc.min_nvme_gb:
            return False
        return not (hc.min_network_gbps is not None and srv.specs.network_gbps + ZERO_TOL < hc.min_network_gbps)

    @staticmethod
    def _compute_integrality_gap(lambda_val: float, lp_relax_lambda: float | None) -> float | None:
        if lp_relax_lambda is None:
            return None
        if lambda_val <= ZERO_TOL:
            return 0.0
        return max(0.0, (lambda_val - lp_relax_lambda) / lambda_val)

    @staticmethod
    def _compute_pareto_delta(eval1: EvaluatedSolution, eval2b: EvaluatedSolution) -> ParetoDelta | None:
        improved: dict[CriterionKey, tuple[float, float]] = {}
        has_worsened = False
        for key in CriterionKey:
            v1 = eval1.achieved_criteria[key]
            v2 = eval2b.achieved_criteria[key]
            if CRITERION_DIRECTIONS[key] == GoalDirection.LE:
                if v2 > v1 + PARETO_IMPROVE_TOL:
                    has_worsened = True
                elif v1 - v2 > PARETO_IMPROVE_TOL:
                    improved[key] = (v1, v2)
            else:
                if v2 < v1 - PARETO_IMPROVE_TOL:
                    has_worsened = True
                elif v2 - v1 > PARETO_IMPROVE_TOL:
                    improved[key] = (v1, v2)

        sum1 = eval1.weighted_sum_avg * len(CriterionKey)
        sum2 = eval2b.weighted_sum_avg * len(CriterionKey)
        is_sum_improved = sum1 - sum2 > PARETO_IMPROVE_TOL
        is_pareto_better = (not has_worsened and len(improved) > 0) or is_sum_improved
        if not is_pareto_better:
            return None
        return ParetoDelta(
            phase1_lambda=eval1.lambda_value,
            phase2_lambda=eval2b.lambda_value,
            phase1_weighted_sum=sum1,
            phase2_weighted_sum=sum2,
            improved_criteria=improved,
        )

    def _build_discrete_ranking(
        self,
        problem: OptimizationProblem,
        feasible: list[ServerConfiguration],
        denominators: dict[CriterionKey, float],
    ) -> tuple[DiscreteRankingItem, ...]:
        if problem.settings.mode != OptimizationMode.DISCRETE_SELECTION:
            return ()
        eligible = [srv for srv in feasible if self._server_meets_discrete_limits(srv, problem.hard_constraints)]
        efficient_ids = find_pareto_efficient_ids(eligible)
        catalog_by_id = {srv.id: srv for srv in eligible}
        items_with_key: list[tuple[tuple[float, float, float, float], DiscreteRankingItem]] = []
        for srv in eligible:
            ev = evaluate_solution_from_counts({srv.id: 1}, catalog_by_id, problem.goals, denominators)
            weighted_desirable = sum(
                d.normalized_weight * d.desirable_deviation / d.normalization_denominator for d in ev.deviations
            )
            w_sum = ev.weighted_sum_avg * len(CriterionKey)
            sort_key = (
                round(ev.lambda_value, 7),
                round(w_sum, 7),
                -round(weighted_desirable, 7),
                srv.specs.monthly_cost_rub,
            )
            items_with_key.append(
                (
                    sort_key,
                    DiscreteRankingItem(
                        server_id=srv.id,
                        provider=srv.provider,
                        name=srv.name,
                        region=srv.region,
                        lambda_value=ev.lambda_value,
                        weighted_sum=w_sum,
                        monthly_cost_rub=srv.specs.monthly_cost_rub,
                        is_pareto_efficient=srv.id in efficient_ids,
                        weighted_deviations={d.criterion: d.weighted_deviation for d in ev.deviations},
                    ),
                )
            )
        items_with_key.sort(key=lambda pair: pair[0])
        return tuple(item for _, item in items_with_key)

    @staticmethod
    def _build_selected_nodes(
        counts: dict[UUID, int],
        catalog_by_id: dict[UUID, ServerConfiguration],
    ) -> tuple[SelectedNode, ...]:
        nodes = [
            SelectedNode(
                server_id=srv_id,
                server_version=catalog_by_id[srv_id].version_number,
                provider=catalog_by_id[srv_id].provider,
                name=catalog_by_id[srv_id].name,
                region=catalog_by_id[srv_id].region,
                count=count,
                unit_cost_rub=catalog_by_id[srv_id].specs.monthly_cost_rub,
            )
            for srv_id, count in counts.items()
            if count > 0
        ]
        nodes.sort(key=lambda n: (-n.count, n.provider, n.name))
        return tuple(nodes)

    @staticmethod
    def _infeasible_outcome(
        started: float,
        payoff_table: PayoffTable | None,
        warnings: tuple[str, ...] = (),
    ) -> OptimizationOutcome:
        return OptimizationOutcome(
            status=OptimizationStatus.INFEASIBLE,
            selected_nodes=(),
            achieved_criteria={},
            deviations=(),
            lambda_value=None,
            weighted_sum_avg=None,
            lp_relaxation_lambda=None,
            integrality_gap=None,
            is_pareto_restored=False,
            pareto_delta=None,
            ranking=(),
            payoff_table=payoff_table,
            warnings=warnings,
            solve_time_ms=(time.perf_counter() - started) * 1000.0,
        )
