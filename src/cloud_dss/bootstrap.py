"""Composition Root wiring API, Worker, and Test dependency graphs explicitly."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import redis.asyncio as aioredis
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.ext.asyncio import create_async_engine

from cloud_dss.adapters.redis_cache import RedisCache
from cloud_dss.adapters.redis_streams import RedisStreamEventPublisher
from cloud_dss.adapters.security import Argon2PasswordHasher
from cloud_dss.adapters.security import JwtTokenService
from cloud_dss.adapters.solvers.pyomo_chebyshev import PyomoChebyshevSolver
from cloud_dss.config import Settings
from cloud_dss.domain.ports import AbstractOptimizationEngine
from cloud_dss.service_layer.handlers import ServiceDependencies
from cloud_dss.service_layer.handlers import build_api_message_bus
from cloud_dss.service_layer.handlers import build_worker_message_bus
from cloud_dss.service_layer.message_bus import MessageBus
from cloud_dss.service_layer.sqlalchemy_uow import SqlAlchemyUnitOfWork
from cloud_dss.service_layer.unit_of_work import AbstractUnitOfWork


@dataclass(slots=True)
class AppContainer:
    """Wired runtime dependency graph shared across API or Worker lifecycle."""

    settings: Settings
    db_engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    redis_client: aioredis.Redis
    cache: RedisCache
    event_publisher: RedisStreamEventPublisher
    solver_engine: AbstractOptimizationEngine
    password_hasher: Argon2PasswordHasher
    token_service: JwtTokenService
    uow_factory: Callable[[], AbstractUnitOfWork]
    api_bus: MessageBus
    worker_bus: MessageBus

    async def close(self) -> None:
        """Gracefully close Redis and PostgreSQL connection pools."""
        await self.redis_client.aclose()
        await self.db_engine.dispose()


class _UowFactory:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    def __call__(self) -> AbstractUnitOfWork:
        return SqlAlchemyUnitOfWork(self._session_factory)


def create_container(
    settings: Settings,
    *,
    engine_override: AbstractOptimizationEngine | None = None,
) -> AppContainer:
    """Build explicit production or test container from Settings."""
    db_engine = create_async_engine(settings.database_url, future=True)
    session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(db_engine, expire_on_commit=False)
    redis_client: aioredis.Redis = aioredis.from_url(settings.redis_url, decode_responses=True)
    cache = RedisCache(redis_client)
    event_publisher = RedisStreamEventPublisher(redis_client)
    solver_engine: AbstractOptimizationEngine = (
        engine_override if engine_override is not None else PyomoChebyshevSolver()
    )
    password_hasher = Argon2PasswordHasher()
    token_service = JwtTokenService(secret=settings.jwt_secret, ttl_hours=settings.jwt_ttl_hours)
    uow_factory = _UowFactory(session_factory)

    deps = ServiceDependencies(
        uow_factory=uow_factory,
        engine=solver_engine,
        cache=cache,
        password_hasher=password_hasher,
        event_publisher=event_publisher,
        payoff_cache_ttl_seconds=settings.payoff_cache_ttl_seconds,
        run_cache_ttl_seconds=settings.run_cache_ttl_seconds,
        solver_time_limit_seconds=settings.solver_time_limit_seconds,
        solver_mip_rel_gap=settings.solver_mip_rel_gap,
    )
    api_bus = build_api_message_bus(deps)
    worker_bus = build_worker_message_bus(deps)

    return AppContainer(
        settings=settings,
        db_engine=db_engine,
        session_factory=session_factory,
        redis_client=redis_client,
        cache=cache,
        event_publisher=event_publisher,
        solver_engine=solver_engine,
        password_hasher=password_hasher,
        token_service=token_service,
        uow_factory=uow_factory,
        api_bus=api_bus,
        worker_bus=worker_bus,
    )
