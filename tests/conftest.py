"""Shared pytest fixtures for Cloud-DSS."""

from __future__ import annotations

import pytest

from cloud_dss.config import Settings


@pytest.fixture
def test_settings() -> Settings:
    """Provide isolated test settings pointing to test PostgreSQL and Redis DB 1."""
    return Settings(
        app_env="test",
        database_url="postgresql+asyncpg://cloud_dss:cloud_dss@localhost:5432/cloud_dss_test",
        redis_url="redis://localhost:6379/1",
        jwt_secret="test-jwt-secret-key-at-least-32-characters-long",
        cookie_secure=False,
        seed_demo_users=True,
    )
