"""Redis Streams publisher/consumer helpers, DLQ management, and user-scoped SSE Pub/Sub."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from typing import Final
from uuid import UUID

import redis.asyncio as aioredis
from redis.exceptions import ResponseError

from cloud_dss.domain.events import OutboxEnvelope

EVENT_STREAM_KEY: Final[str] = "dss:events"
DLQ_STREAM_KEY: Final[str] = "dss:events:dlq"
SSE_CHANNEL_PREFIX: Final[str] = "sse:user:"
type RedisFieldT = bytes | bytearray | memoryview[int] | str | int | float


@dataclass(frozen=True, slots=True)
class StreamMessage:
    """Single Redis Stream entry delivered to a consumer group."""

    message_id: str
    fields: dict[str, str]


@dataclass(frozen=True, slots=True)
class StreamStats:
    """Live Redis Streams operational telemetry."""

    stream_key: str
    stream_length: int
    dlq_length: int
    consumer_group: str
    pending_count: int


def sse_channel_for_user(owner_id: UUID) -> str:
    """Return the user-scoped Redis Pub/Sub channel name."""
    return f"{SSE_CHANNEL_PREFIX}{owner_id}"


class RedisStreamEventPublisher:
    """Redis Streams + Pub/Sub adapter implementing AbstractEventPublisher."""

    def __init__(self, client: aioredis.Redis) -> None:
        self._client = client

    async def publish(self, event: OutboxEnvelope) -> str:
        """Append an OutboxEnvelope to the Redis event stream (XADD)."""
        fields: dict[RedisFieldT, RedisFieldT] = {
            "seq_id": str(event.seq_id),
            "event_id": str(event.event_id),
            "event_type": event.event_type,
            "aggregate_type": event.aggregate_type,
            "aggregate_id": str(event.aggregate_id),
            "owner_id": str(event.owner_id) if event.owner_id is not None else "",
            "correlation_id": str(event.correlation_id),
            "causation_id": str(event.causation_id) if event.causation_id is not None else "",
            "payload_json": json.dumps(event.payload, ensure_ascii=False, separators=(",", ":")),
            "occurred_at": event.occurred_at.isoformat(),
        }
        stream_id: Any = await self._client.xadd(EVENT_STREAM_KEY, fields)
        return str(stream_id)

    async def notify_sse(self, owner_id: UUID, payload: dict[str, object]) -> None:
        """Publish a real-time notification to the user's scoped SSE Pub/Sub channel."""
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        await self._client.publish(sse_channel_for_user(owner_id), encoded)

    async def ensure_consumer_group(self, group_name: str) -> None:
        """Create the Redis Stream consumer group idempotently (MKSTREAM)."""
        try:
            await self._client.xgroup_create(EVENT_STREAM_KEY, group_name, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def read_group(
        self,
        group_name: str,
        consumer_name: str,
        count: int = 10,
        block_ms: int = 1000,
    ) -> list[StreamMessage]:
        """Read undelivered messages for a consumer group via XREADGROUP."""
        raw: Any = await self._client.xreadgroup(
            groupname=group_name,
            consumername=consumer_name,
            streams={EVENT_STREAM_KEY: ">"},
            count=count,
            block=block_ms,
        )
        return _parse_xread_response(raw)

    async def autoclaim_pending(
        self,
        group_name: str,
        consumer_name: str,
        min_idle_ms: int = 10_000,
        count: int = 10,
    ) -> list[StreamMessage]:
        """Reclaim stalled pending entries (PEL) via XAUTOCLAIM."""
        try:
            raw: Any = await self._client.xautoclaim(
                name=EVENT_STREAM_KEY,
                groupname=group_name,
                consumername=consumer_name,
                min_idle_time=min_idle_ms,
                start_id="0-0",
                count=count,
            )
        except ResponseError:
            return []
        if not isinstance(raw, (list, tuple)) or len(raw) < 2:
            return []
        entries = raw[1]
        if not isinstance(entries, list):
            return []
        return _parse_entries(entries)

    async def ack(self, group_name: str, message_id: str) -> None:
        """Acknowledge message processing via XACK."""
        await self._client.xack(EVENT_STREAM_KEY, group_name, message_id)

    async def send_to_dlq(
        self,
        original_message_id: str,
        fields: dict[str, str],
        error_text: str,
        attempts: int,
    ) -> str:
        """Write failed message metadata and payload to the Dead Letter Queue stream."""
        dlq_fields: dict[RedisFieldT, RedisFieldT] = {}
        for k, v in fields.items():
            dlq_fields[k] = v
        dlq_fields["original_message_id"] = original_message_id
        dlq_fields["error_text"] = error_text[:500]
        dlq_fields["attempts"] = str(attempts)
        dlq_id: Any = await self._client.xadd(DLQ_STREAM_KEY, dlq_fields)
        return str(dlq_id)

    async def get_stream_stats(self, group_name: str) -> StreamStats:
        """Collect stream length, DLQ length, and pending PEL count for observability."""
        stream_len = int(await self._client.xlen(EVENT_STREAM_KEY))
        dlq_len = int(await self._client.xlen(DLQ_STREAM_KEY))
        pending_count = 0
        try:
            pending_info: Any = await self._client.xpending(EVENT_STREAM_KEY, group_name)
            if isinstance(pending_info, dict):
                pending_count = int(pending_info.get("pending", 0))
        except ResponseError:
            pending_count = 0
        return StreamStats(
            stream_key=EVENT_STREAM_KEY,
            stream_length=stream_len,
            dlq_length=dlq_len,
            consumer_group=group_name,
            pending_count=pending_count,
        )


def _parse_xread_response(raw: Any) -> list[StreamMessage]:
    if not raw or not isinstance(raw, list):
        return []
    messages: list[StreamMessage] = []
    for stream_block in raw:
        if not isinstance(stream_block, (list, tuple)) or len(stream_block) < 2:
            continue
        entries = stream_block[1]
        if isinstance(entries, list):
            messages.extend(_parse_entries(entries))
    return messages


def _parse_entries(entries: list[Any]) -> list[StreamMessage]:
    parsed: list[StreamMessage] = []
    for item in entries:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        msg_id = str(item[0])
        raw_fields = item[1]
        if isinstance(raw_fields, dict):
            parsed.append(
                StreamMessage(
                    message_id=msg_id,
                    fields={str(k): str(v) for k, v in raw_fields.items()},
                )
            )
    return parsed
