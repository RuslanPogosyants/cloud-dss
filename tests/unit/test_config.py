"""Unit tests for typed configuration and logging setup."""

from __future__ import annotations

import pytest

from cloud_dss.config import Settings
from cloud_dss.logging_setup import configure_logging
from cloud_dss.logging_setup import get_logger


def test_settings_rejects_short_jwt_secret_when_prod_environment() -> None:
    with pytest.raises(ValueError, match="JWT_SECRET"):
        Settings(app_env="prod", jwt_secret="short-secret")


def test_settings_parses_allowed_origins_list_when_comma_separated() -> None:
    settings = Settings(
        app_env="dev",
        allowed_origins="http://localhost:8000, http://127.0.0.1:8000",
    )

    assert settings.allowed_origins_list == [
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ]


def test_logging_setup_updates_canonical_logger_when_configured() -> None:
    configured = configure_logging("cloud_dss_api")
    current = get_logger()

    assert configured.name == "cloud_dss_api"
    assert current is configured
