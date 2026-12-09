"""Typed application settings loaded from environment variables."""

from __future__ import annotations

from typing import Final

from pydantic import model_validator
from pydantic_settings import BaseSettings
from pydantic_settings import SettingsConfigDict

MIN_PROD_JWT_SECRET_LEN: Final[int] = 32


class Settings(BaseSettings):
    """Runtime configuration for Cloud-DSS API, worker, and tests."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "dev"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    allowed_origins: str = "http://localhost:8000,http://127.0.0.1:8000"

    database_url: str = "postgresql+asyncpg://cloud_dss:cloud_dss@localhost:5432/cloud_dss"
    test_database_url: str = "postgresql+asyncpg://cloud_dss:cloud_dss@localhost:5432/cloud_dss_test"

    redis_url: str = "redis://localhost:6379/0"
    test_redis_url: str = "redis://localhost:6379/1"

    jwt_secret: str = "dev-only-change-me-in-production-min-32-chars-cloud-dss"
    jwt_ttl_hours: int = 24
    cookie_secure: bool = False

    seed_demo_users: bool = True
    demo_analyst_email: str = "analyst@cloud-dss.local"
    demo_analyst_password: str = "AnalystPassword123!"
    demo_admin_email: str = "admin@cloud-dss.local"
    demo_admin_password: str = "AdminPassword123!"

    solver_time_limit_seconds: float = 15.0
    solver_mip_rel_gap: float = 1e-7

    payoff_cache_ttl_seconds: int = 600
    catalog_cache_ttl_seconds: int = 300
    run_cache_ttl_seconds: int = 600

    outbox_poll_interval_seconds: float = 0.5
    outbox_batch_size: int = 50
    worker_consumer_group: str = "dss_analytics_group"
    worker_consumer_name: str = "worker-1"
    worker_heartbeat_path: str = "/tmp/worker.heartbeat"
    worker_max_retries: int = 3

    @model_validator(mode="after")
    def _validate_prod_security(self) -> Settings:
        if self.app_env.lower() == "prod" and len(self.jwt_secret) < MIN_PROD_JWT_SECRET_LEN:
            msg = f"JWT_SECRET must be at least {MIN_PROD_JWT_SECRET_LEN} characters in prod environment"
            raise ValueError(msg)
        return self

    @property
    def allowed_origins_list(self) -> list[str]:
        """Return normalized list of allowed CORS/CSRF origins."""
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]
