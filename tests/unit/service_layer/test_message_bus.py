"""Unit tests for MessageBus separation between API CommandBus and Worker EventBus."""

from __future__ import annotations

from uuid import UUID
from uuid import uuid4

import pytest

from cloud_dss.domain.commands import ArchiveServerCommand
from cloud_dss.domain.commands import Command
from cloud_dss.domain.events import DomainEvent
from cloud_dss.domain.events import OptimizationCompleted
from cloud_dss.domain.events import UserProfileUpdated
from cloud_dss.service_layer.message_bus import MessageBus


async def test_api_command_bus_dispatches_command_without_running_event_handlers() -> None:
    handled_commands: list[Command] = []
    handled_events: list[DomainEvent] = []

    async def on_archive(cmd: ArchiveServerCommand) -> str:
        handled_commands.append(cmd)
        return "archived"

    bus = MessageBus(
        command_handlers={ArchiveServerCommand: on_archive},
        event_handlers={},
    )

    result = await bus.handle_command(ArchiveServerCommand(server_id=uuid4()))

    assert result == "archived"
    assert len(handled_commands) == 1
    assert handled_events == []


async def test_worker_event_bus_treats_audit_only_events_as_clean_noop() -> None:
    handled: list[UUID] = []

    async def on_completed(event: OptimizationCompleted) -> None:
        handled.append(event.run_id)

    bus = MessageBus(
        command_handlers={},
        event_handlers={OptimizationCompleted: [on_completed]},
    )

    audit_event = UserProfileUpdated(
        correlation_id=uuid4(),
        aggregate_type="User",
        aggregate_id=uuid4(),
        owner_id=uuid4(),
        user_id=uuid4(),
    )
    opt_event = OptimizationCompleted(
        correlation_id=uuid4(),
        aggregate_type="DecisionScenario",
        aggregate_id=uuid4(),
        owner_id=uuid4(),
        run_id=uuid4(),
        scenario_id=uuid4(),
        lambda_value=0.12,
    )

    was_audit_handled = await bus.handle_event(audit_event)
    was_opt_handled = await bus.handle_event(opt_event)

    assert was_audit_handled is False
    assert was_opt_handled is True
    assert handled == [opt_event.run_id]


async def test_command_bus_raises_key_error_when_command_unregistered() -> None:
    bus = MessageBus(command_handlers={}, event_handlers={})

    with pytest.raises(KeyError):
        await bus.handle_command(ArchiveServerCommand(server_id=uuid4()))
