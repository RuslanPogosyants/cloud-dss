"""Role-separated MessageBus (API CommandBus vs Worker EventBus)."""

from __future__ import annotations

from collections.abc import Awaitable
from collections.abc import Callable
from typing import Any

from cloud_dss.domain.commands import Command
from cloud_dss.domain.events import DomainEvent
from cloud_dss.logging_setup import get_logger

CommandHandler = Callable[[Any], Awaitable[object]]
EventHandler = Callable[[Any], Awaitable[None]]


class MessageBus:
    """Dispatches Commands (API process) or external Events (Worker process)."""

    def __init__(
        self,
        command_handlers: dict[type[Command], CommandHandler],
        event_handlers: dict[type[DomainEvent], list[EventHandler]],
    ) -> None:
        self._command_handlers = command_handlers
        self._event_handlers = event_handlers

    async def handle_command(self, command: Command) -> object:
        """Execute a registered command handler and return its result."""
        cmd_type = type(command)
        handler = self._command_handlers.get(cmd_type)
        if handler is None:
            raise KeyError(f"No command handler registered for {cmd_type.__name__}")
        return await handler(command)

    async def handle_event(self, event: DomainEvent) -> bool:
        """Execute registered event handlers; audit-only events return False cleanly."""
        ev_type = type(event)
        handlers = self._event_handlers.get(ev_type)
        if not handlers:
            get_logger().info(
                "audit_event_acknowledged",
                extra={
                    "event_type": event.event_type,
                    "event_id": str(event.event_id),
                    "correlation_id": str(event.correlation_id),
                },
            )
            return False
        for handler in handlers:
            await handler(event)
        return True
