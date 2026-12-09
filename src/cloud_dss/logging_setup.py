"""Canonical structured JSON logging setup using structlog and stdlib logging."""

from __future__ import annotations

import logging
import sys
from typing import Final

import structlog

DEFAULT_LOGGER_NAME: Final[str] = "cloud_dss"
_active_logger_name: str = DEFAULT_LOGGER_NAME


def configure_logging(service_name: str, level: int = logging.INFO) -> logging.Logger:
    """Configure canonical JSON logger once per process (API or Worker)."""
    global _active_logger_name
    _active_logger_name = service_name

    shared_processors: list[structlog.types.Processor] = [
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    logger = logging.getLogger(service_name)
    logger.handlers.clear()
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    return logger


def get_logger() -> logging.Logger:
    """Return the active canonical stdlib logger for the current process."""
    return logging.getLogger(_active_logger_name)
