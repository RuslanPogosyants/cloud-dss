"""User-scoped SSE stream, System & Event Architecture telemetry, health, and Prometheus metrics."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Final
from uuid import UUID

from fastapi import APIRouter
from fastapi import Request
from fastapi import Response
from fastapi.responses import StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST
from prometheus_client import generate_latest
from sqlalchemy import text

from cloud_dss.adapters.redis_streams import sse_channel_for_user
from cloud_dss.entrypoints.api.dependencies import ContainerDep
from cloud_dss.entrypoints.api.dependencies import CurrentActorDep
from cloud_dss.service_layer.views import get_outbox_stats_and_events_view

SSE_KEEPALIVE_SECONDS: Final[float] = 15.0

router = APIRouter(tags=["system"])


@router.get("/api/v1/events/stream")
async def sse_events_stream(
    request: Request,
    actor: CurrentActorDep,
    container: ContainerDep,
) -> StreamingResponse:
    """User-scoped Server-Sent Events stream backed by Redis Pub/Sub sse:user:{owner_id}."""
    channel = sse_channel_for_user(actor.user_id)

    async def event_generator() -> AsyncIterator[str]:
        pubsub = container.redis_client.pubsub()
        await pubsub.subscribe(channel)
        yield ": connected\n\n"
        try:
            while not await request.is_disconnected():
                try:
                    msg = await asyncio.wait_for(
                        pubsub.get_message(ignore_subscribe_messages=True, timeout=SSE_KEEPALIVE_SECONDS),
                        timeout=SSE_KEEPALIVE_SECONDS + 1.0,
                    )
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if msg is None:
                    yield ": keepalive\n\n"
                    continue
                raw_data = msg.get("data")
                if raw_data is not None:
                    yield f"data: {raw_data}\n\n"
        finally:
            await pubsub.unsubscribe(channel)
            await pubsub.aclose()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/api/v1/system/architecture-stats")
async def get_architecture_stats(
    actor: CurrentActorDep,
    container: ContainerDep,
    correlation_id: UUID | None = None,
) -> dict[str, object]:
    """Return Outbox, Redis Streams, DLQ, Cache, Solver stats and privacy-filtered event log."""
    outbox_data = await get_outbox_stats_and_events_view(
        engine=container.db_engine,
        actor_id=actor.user_id,
        actor_role=actor.role,
        correlation_id=correlation_id,
    )
    stream_stats = await container.event_publisher.get_stream_stats(container.settings.worker_consumer_group)
    cache_stats = await container.cache.get_stats()
    return {
        "outbox_pending": outbox_data["outbox_pending"],
        "outbox_published": outbox_data["outbox_published"],
        "avg_solve_ms": outbox_data["avg_solve_ms"],
        "stream": {
            "stream_key": stream_stats.stream_key,
            "stream_length": stream_stats.stream_length,
            "dlq_length": stream_stats.dlq_length,
            "consumer_group": stream_stats.consumer_group,
            "pending_count": stream_stats.pending_count,
        },
        "cache": {
            "hits": cache_stats.hits,
            "misses": cache_stats.misses,
            "hit_ratio": round(cache_stats.hit_ratio, 4),
            "key_count": cache_stats.key_count,
        },
        "events": outbox_data["events"],
    }


@router.get("/health")
async def health_check(container: ContainerDep) -> dict[str, str]:
    """Liveness and dependency readiness probe checking PostgreSQL and Redis."""
    async with container.db_engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
    await container.redis_client.ping()
    return {"status": "ok", "postgres": "ok", "redis": "ok"}


@router.get("/metrics")
async def prometheus_metrics() -> Response:
    """Expose Prometheus operational counters and solver latency histograms."""
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
