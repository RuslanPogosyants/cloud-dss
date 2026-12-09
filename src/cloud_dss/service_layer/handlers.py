"""Command handlers (API process) and Event handlers (Worker process)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from functools import partial
from typing import Final
from uuid import UUID
from uuid import uuid4

from cloud_dss.adapters.solvers.analytics import SolverAnalyticsService
from cloud_dss.domain.commands import ArchiveServerCommand
from cloud_dss.domain.commands import Command
from cloud_dss.domain.commands import CreateScenarioCommand
from cloud_dss.domain.commands import CreateServerCommand
from cloud_dss.domain.commands import DeleteScenarioCommand
from cloud_dss.domain.commands import RegisterUserCommand
from cloud_dss.domain.commands import RunOptimizationCommand
from cloud_dss.domain.commands import UpdateProfileCommand
from cloud_dss.domain.commands import UpdateScenarioCommand
from cloud_dss.domain.commands import UpdateServerCommand
from cloud_dss.domain.enums import NormalizationMethod
from cloud_dss.domain.enums import OptimizationStatus
from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.events import DomainEvent
from cloud_dss.domain.events import OptimizationCompleted
from cloud_dss.domain.events import ParetoDominanceRestored
from cloud_dss.domain.events import ScenarioInfeasibleDetected
from cloud_dss.domain.events import ServerConfigurationArchived
from cloud_dss.domain.events import ServerConfigurationChanged
from cloud_dss.domain.exceptions import AuthorizationError
from cloud_dss.domain.exceptions import ConcurrencyError
from cloud_dss.domain.exceptions import ConflictError
from cloud_dss.domain.exceptions import NotFoundError
from cloud_dss.domain.exceptions import OptimizationError
from cloud_dss.domain.model import DecisionScenario
from cloud_dss.domain.model import OptimizationRun
from cloud_dss.domain.model import ScenarioConfigUpdate
from cloud_dss.domain.model import ServerConfiguration
from cloud_dss.domain.model import ServerSpecUpdate
from cloud_dss.domain.model import User
from cloud_dss.domain.model import UserProfileUpdate
from cloud_dss.domain.ports import AbstractCache
from cloud_dss.domain.ports import AbstractEventPublisher
from cloud_dss.domain.ports import AbstractOptimizationEngine
from cloud_dss.domain.ports import AbstractPasswordHasher
from cloud_dss.domain.ports import OptimizationProblem
from cloud_dss.domain.value_objects import PayoffTable
from cloud_dss.logging_setup import get_logger
from cloud_dss.service_layer.message_bus import CommandHandler
from cloud_dss.service_layer.message_bus import EventHandler
from cloud_dss.service_layer.message_bus import MessageBus
from cloud_dss.service_layer.serialization import build_payoff_cache_key
from cloud_dss.service_layer.serialization import deserialize_payoff_table
from cloud_dss.service_layer.serialization import deserialize_problem_snapshot
from cloud_dss.service_layer.serialization import serialize_infeasibility_report
from cloud_dss.service_layer.serialization import serialize_method_benchmark
from cloud_dss.service_layer.serialization import serialize_pareto_delta
from cloud_dss.service_layer.serialization import serialize_payoff_table
from cloud_dss.service_layer.serialization import serialize_problem_snapshot
from cloud_dss.service_layer.serialization import serialize_romero_frontier
from cloud_dss.service_layer.serialization import serialize_weight_sensitivity
from cloud_dss.service_layer.unit_of_work import AbstractUnitOfWork

STALE_UPDATE_MAX_ATTEMPTS: Final[int] = 4


@dataclass(frozen=True, slots=True)
class ServiceDependencies:
    """Explicit dependency container injected into service_layer handlers."""

    uow_factory: Callable[[], AbstractUnitOfWork]
    engine: AbstractOptimizationEngine
    cache: AbstractCache
    password_hasher: AbstractPasswordHasher
    event_publisher: AbstractEventPublisher | None = None
    payoff_cache_ttl_seconds: int = 600
    run_cache_ttl_seconds: int = 600
    solver_time_limit_seconds: float = 15.0
    solver_mip_rel_gap: float = 1e-7


def _check_scenario_access(scenario: DecisionScenario, actor_id: UUID, actor_role: UserRole) -> None:
    if scenario.owner_id != actor_id and actor_role != UserRole.ADMIN:
        raise AuthorizationError("Access denied for scenario owned by another user")


async def _invalidate_catalog_cache_best_effort(cache: AbstractCache) -> None:
    try:
        await cache.delete_by_prefix("catalog:")
    except OSError:
        get_logger().warning("catalog_cache_invalidation_skipped")


async def handle_register_user(cmd: RegisterUserCommand, deps: ServiceDependencies) -> UUID:
    """Register a new analyst account with Argon2id password hashing."""
    password_hash = await asyncio.to_thread(deps.password_hasher.hash_password, cmd.plain_password)
    async with deps.uow_factory() as uow:
        existing = await uow.users.get_by_email(cmd.email)
        if existing is not None:
            raise ConflictError("Пользователь с таким email уже зарегистрирован")
        user = User(
            id=uuid4(),
            email=cmd.email,
            password_hash=password_hash,
            full_name=cmd.full_name,
            role=UserRole.ANALYST,
        )
        await uow.users.add(user)
        await uow.commit()
        return user.id


async def handle_update_profile(cmd: UpdateProfileCommand, deps: ServiceDependencies) -> UUID:
    """Update authenticated user profile and default solver preferences."""
    async with deps.uow_factory() as uow:
        user = await uow.users.get(cmd.user_id)
        if user is None:
            raise NotFoundError("Пользователь не найден")
        user.update_profile(
            UserProfileUpdate(
                full_name=cmd.full_name,
                default_normalization=cmd.default_normalization,
                default_mode=cmd.default_mode,
            ),
            correlation_id=cmd.correlation_id,
        )
        await uow.users.save(user)
        await uow.commit()
        return user.id


async def handle_create_server(cmd: CreateServerCommand, deps: ServiceDependencies) -> UUID:
    """Create a new server configuration in the cloud catalog."""
    async with deps.uow_factory() as uow:
        server = ServerConfiguration(
            id=uuid4(),
            provider=cmd.provider,
            name=cmd.name,
            region=cmd.region,
            is_fz152_compliant=cmd.is_fz152_compliant,
            specs=cmd.specs,
        )
        await uow.servers.add(server)
        await uow.commit()
    await _invalidate_catalog_cache_best_effort(deps.cache)
    return server.id


async def handle_update_server(cmd: UpdateServerCommand, deps: ServiceDependencies) -> UUID:
    """Update an existing server configuration and emit ServerConfigurationChanged."""
    async with deps.uow_factory() as uow:
        server = await uow.servers.get(cmd.server_id)
        if server is None:
            raise NotFoundError("Конфигурация сервера не найдена")
        loaded_version = server.version_number
        server.update_specs(
            ServerSpecUpdate(
                provider=cmd.provider,
                name=cmd.name,
                region=cmd.region,
                is_fz152_compliant=cmd.is_fz152_compliant,
                specs=cmd.specs,
            ),
            correlation_id=cmd.correlation_id,
        )
        await uow.servers.save(server, expected_version=loaded_version)
        await uow.commit()
    await _invalidate_catalog_cache_best_effort(deps.cache)
    return server.id


async def handle_archive_server(cmd: ArchiveServerCommand, deps: ServiceDependencies) -> UUID:
    """Archive a server configuration and emit ServerConfigurationArchived."""
    async with deps.uow_factory() as uow:
        server = await uow.servers.get(cmd.server_id)
        if server is None:
            raise NotFoundError("Конфигурация сервера не найдена")
        loaded_version = server.version_number
        server.archive(correlation_id=cmd.correlation_id)
        await uow.servers.save(server, expected_version=loaded_version)
        await uow.commit()
    await _invalidate_catalog_cache_best_effort(deps.cache)
    return server.id


async def handle_create_scenario(cmd: CreateScenarioCommand, deps: ServiceDependencies) -> UUID:
    """Create a new DecisionScenario aggregate."""
    async with deps.uow_factory() as uow:
        scenario = DecisionScenario(
            id=uuid4(),
            owner_id=cmd.owner_id,
            title=cmd.title,
            description=cmd.description,
            goals=cmd.goals,
            hard_constraints=cmd.hard_constraints,
            settings=cmd.settings,
        )
        await uow.scenarios.add(scenario)
        await uow.commit()
        return scenario.id


async def handle_update_scenario(cmd: UpdateScenarioCommand, deps: ServiceDependencies) -> UUID:
    """Update a DecisionScenario owned by the actor (marks scenario stale)."""
    async with deps.uow_factory() as uow:
        scenario = await uow.scenarios.get(cmd.scenario_id)
        if scenario is None:
            raise NotFoundError("Сценарий не найден")
        _check_scenario_access(scenario, cmd.actor_id, cmd.actor_role)
        loaded_version = scenario.version_number
        scenario.update_configuration(
            ScenarioConfigUpdate(
                title=cmd.title,
                description=cmd.description,
                goals=cmd.goals,
                hard_constraints=cmd.hard_constraints,
                settings=cmd.settings,
            ),
            correlation_id=cmd.correlation_id,
        )
        await uow.scenarios.save(scenario, expected_version=loaded_version)
        await uow.commit()
        return scenario.id


async def handle_delete_scenario(cmd: DeleteScenarioCommand, deps: ServiceDependencies) -> UUID:
    """Delete a DecisionScenario owned by the actor (cascades runs via FK)."""
    async with deps.uow_factory() as uow:
        scenario = await uow.scenarios.get(cmd.scenario_id)
        if scenario is None:
            raise NotFoundError("Сценарий не найден")
        _check_scenario_access(scenario, cmd.actor_id, cmd.actor_role)
        await uow.scenarios.delete(cmd.scenario_id)
        await uow.commit()
        return cmd.scenario_id


async def _resolve_cached_payoff_table(
    scenario: DecisionScenario,
    active_servers: list[ServerConfiguration],
    deps: ServiceDependencies,
) -> PayoffTable | None:
    if scenario.settings.normalization != NormalizationMethod.PAYOFF_TABLE:
        return None
    cache_key = build_payoff_cache_key(active_servers, scenario.settings.mode, scenario.hard_constraints)
    cached_raw = await deps.cache.get_json(cache_key)
    if cached_raw is not None:
        return deserialize_payoff_table(cached_raw)

    base_problem = OptimizationProblem(
        goals=scenario.goals,
        hard_constraints=scenario.hard_constraints,
        settings=scenario.settings,
        catalog=tuple(active_servers),
        time_limit_seconds=deps.solver_time_limit_seconds,
        mip_rel_gap=deps.solver_mip_rel_gap,
    )
    try:
        payoff = await asyncio.to_thread(deps.engine.compute_payoff_table, base_problem)
    except OptimizationError:
        return None
    await deps.cache.set_json(cache_key, serialize_payoff_table(payoff), deps.payoff_cache_ttl_seconds)
    return payoff


async def handle_run_optimization(cmd: RunOptimizationCommand, deps: ServiceDependencies) -> UUID:
    """Run synchronous Chebyshev/Extended GP optimization and enqueue async analytics via Outbox."""
    async with deps.uow_factory() as uow:
        scenario = await uow.scenarios.get(cmd.scenario_id)
        if scenario is None:
            raise NotFoundError("Сценарий не найден")
        _check_scenario_access(scenario, cmd.actor_id, cmd.actor_role)
        loaded_version = scenario.version_number
        active_servers = await uow.servers.list_active()

        payoff_table = await _resolve_cached_payoff_table(scenario, active_servers, deps)
        problem = OptimizationProblem(
            goals=scenario.goals,
            hard_constraints=scenario.hard_constraints,
            settings=scenario.settings,
            catalog=tuple(active_servers),
            payoff_table=payoff_table,
            time_limit_seconds=deps.solver_time_limit_seconds,
            mip_rel_gap=deps.solver_mip_rel_gap,
        )
        outcome = await asyncio.to_thread(deps.engine.solve, problem)
        effective_payoff = outcome.payoff_table if outcome.payoff_table is not None else payoff_table
        snapshot_problem = OptimizationProblem(
            goals=problem.goals,
            hard_constraints=problem.hard_constraints,
            settings=problem.settings,
            catalog=problem.catalog,
            payoff_table=effective_payoff,
            time_limit_seconds=problem.time_limit_seconds,
            mip_rel_gap=problem.mip_rel_gap,
        )
        run = OptimizationRun(
            id=uuid4(),
            scenario_id=scenario.id,
            owner_id=scenario.owner_id,
            status=outcome.status,
            mode=scenario.settings.mode,
            normalization=scenario.settings.normalization,
            alpha=scenario.settings.alpha,
            lambda_value=outcome.lambda_value,
            lp_relaxation_lambda=outcome.lp_relaxation_lambda,
            integrality_gap=outcome.integrality_gap,
            is_pareto_restored=outcome.is_pareto_restored,
            pareto_delta=outcome.pareto_delta,
            input_snapshot=serialize_problem_snapshot(snapshot_problem),
            selected_nodes=outcome.selected_nodes,
            achieved_criteria=outcome.achieved_criteria,
            deviations=outcome.deviations,
            ranking=outcome.ranking,
            payoff_table=effective_payoff,
            warnings=outcome.warnings,
            solve_time_ms=outcome.solve_time_ms,
            correlation_id=cmd.correlation_id,
            created_at=datetime.now(UTC),
        )
        await uow.runs.add(run)
        await uow.create_pending_analytics(run.id)
        scenario.record_optimization_run(run, correlation_id=cmd.correlation_id)
        await uow.scenarios.save(scenario, expected_version=loaded_version)
        await uow.commit()
        get_logger().info(
            "optimization_completed",
            extra={
                "scenario_id": str(scenario.id),
                "run_id": str(run.id),
                "status": run.status.value,
                "lambda_value": run.lambda_value,
                "correlation_id": str(cmd.correlation_id),
            },
        )
        return run.id


async def handle_optimization_completed(event: OptimizationCompleted, deps: ServiceDependencies) -> None:
    """Worker handler: compute Romero frontier, sensitivity, and 3-method benchmark from input_snapshot."""
    async with deps.uow_factory() as uow:
        run = await uow.runs.get(event.run_id)
        if run is None or run.status != OptimizationStatus.OPTIMAL:
            return
        problem = deserialize_problem_snapshot(run.input_snapshot)
        analytics_svc = SolverAnalyticsService(deps.engine)
        result = await asyncio.to_thread(analytics_svc.compute_full_analytics, problem, run.selected_nodes)

        romero_json = serialize_romero_frontier(result.romero_frontier)
        sensitivity_json = serialize_weight_sensitivity(result.weight_sensitivity, result.stability_index)
        benchmark_json = serialize_method_benchmark(result.method_benchmark)
        await uow.update_analytics_result(run.id, romero_json, sensitivity_json, benchmark_json)
        await uow.commit()

    await deps.cache.set_json(
        f"run_analytics:{run.id}",
        {
            "owner_id": str(run.owner_id),
            "status": "ready",
            "romero_frontier": romero_json,
            "weight_sensitivity": sensitivity_json,
            "method_benchmark": benchmark_json,
        },
        deps.run_cache_ttl_seconds,
    )
    if deps.event_publisher is not None and event.owner_id is not None:
        await deps.event_publisher.notify_sse(
            event.owner_id,
            {
                "event": "analytics_ready",
                "run_id": str(event.run_id),
                "scenario_id": str(event.scenario_id),
                "correlation_id": str(event.correlation_id),
                "status": "ready",
            },
        )


async def handle_pareto_dominance_restored(event: ParetoDominanceRestored, deps: ServiceDependencies) -> None:
    """Worker handler: update ONLY pareto_delta_json without overwriting status or analytics."""
    delta_json = serialize_pareto_delta(event.pareto_delta)
    async with deps.uow_factory() as uow:
        await uow.update_pareto_delta(event.run_id, delta_json)
        await uow.commit()


async def handle_scenario_infeasible_detected(event: ScenarioInfeasibleDetected, deps: ServiceDependencies) -> None:
    """Worker handler: compute Phase-0 Elastic Relaxation from input_snapshot and notify SSE."""
    async with deps.uow_factory() as uow:
        run = await uow.runs.get(event.run_id)
        if run is None:
            return
        problem = deserialize_problem_snapshot(run.input_snapshot)
        report = await asyncio.to_thread(deps.engine.compute_elastic_relaxation, problem)
        report_json = serialize_infeasibility_report(report)
        await uow.update_infeasibility_report(run.id, report_json)
        await uow.commit()

    if deps.event_publisher is not None and event.owner_id is not None:
        await deps.event_publisher.notify_sse(
            event.owner_id,
            {
                "event": "infeasibility_ready",
                "run_id": str(event.run_id),
                "scenario_id": str(event.scenario_id),
                "correlation_id": str(event.correlation_id),
                "status": "ready",
            },
        )


async def _mark_single_scenario_stale_with_retry(
    scenario_id: UUID,
    server_id: UUID,
    reason: str,
    event: ServerConfigurationChanged | ServerConfigurationArchived,
    deps: ServiceDependencies,
) -> UUID | None:
    for _ in range(STALE_UPDATE_MAX_ATTEMPTS):
        try:
            async with deps.uow_factory() as uow:
                scenario = await uow.scenarios.get(scenario_id)
                if scenario is None:
                    return None
                loaded_version = scenario.version_number
                scenario.mark_stale_from_catalog(
                    server_id=server_id,
                    reason=reason,
                    correlation_id=event.correlation_id,
                    causation_id=event.event_id,
                )
                await uow.scenarios.save(scenario, expected_version=loaded_version)
                await uow.commit()
                return scenario.owner_id
        except ConcurrencyError:
            continue
    return None


async def handle_server_catalog_mutated(
    event: ServerConfigurationChanged | ServerConfigurationArchived,
    deps: ServiceDependencies,
) -> None:
    """Worker handler: clear payoff/catalog cache and mark affected latest scenarios stale."""
    await deps.cache.delete_by_prefix("payoff:")
    await deps.cache.delete_by_prefix("catalog:")

    async with deps.uow_factory() as uow:
        scenario_ids = await uow.find_stale_scenario_ids_for_server(
            server_id=event.server_id,
            new_version=event.new_version_number,
        )

    is_archived = isinstance(event, ServerConfigurationArchived)
    reason = "Сервер из расчёта архивирован" if is_archived else "Характеристики сервера в каталоге изменены"

    for scenario_id in scenario_ids:
        owner_id = await _mark_single_scenario_stale_with_retry(
            scenario_id=scenario_id,
            server_id=event.server_id,
            reason=reason,
            event=event,
            deps=deps,
        )
        if owner_id is not None and deps.event_publisher is not None:
            await deps.event_publisher.notify_sse(
                owner_id,
                {
                    "event": "scenario_stale",
                    "scenario_id": str(scenario_id),
                    "server_id": str(event.server_id),
                    "reason": reason,
                    "correlation_id": str(event.correlation_id),
                },
            )


def build_api_message_bus(deps: ServiceDependencies) -> MessageBus:
    """Construct API CommandBus (commands only; heavy event handlers stay in Worker)."""
    command_handlers: dict[type[Command], CommandHandler] = {
        RegisterUserCommand: partial(handle_register_user, deps=deps),
        UpdateProfileCommand: partial(handle_update_profile, deps=deps),
        CreateServerCommand: partial(handle_create_server, deps=deps),
        UpdateServerCommand: partial(handle_update_server, deps=deps),
        ArchiveServerCommand: partial(handle_archive_server, deps=deps),
        CreateScenarioCommand: partial(handle_create_scenario, deps=deps),
        UpdateScenarioCommand: partial(handle_update_scenario, deps=deps),
        DeleteScenarioCommand: partial(handle_delete_scenario, deps=deps),
        RunOptimizationCommand: partial(handle_run_optimization, deps=deps),
    }
    return MessageBus(command_handlers=command_handlers, event_handlers={})


def build_worker_message_bus(deps: ServiceDependencies) -> MessageBus:
    """Construct Worker EventBus handling external Redis Stream events."""
    event_handlers: dict[type[DomainEvent], list[EventHandler]] = {
        OptimizationCompleted: [partial(handle_optimization_completed, deps=deps)],
        ParetoDominanceRestored: [partial(handle_pareto_dominance_restored, deps=deps)],
        ScenarioInfeasibleDetected: [partial(handle_scenario_infeasible_detected, deps=deps)],
        ServerConfigurationChanged: [partial(handle_server_catalog_mutated, deps=deps)],
        ServerConfigurationArchived: [partial(handle_server_catalog_mutated, deps=deps)],
    }
    return MessageBus(command_handlers={}, event_handlers=event_handlers)
