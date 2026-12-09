"""FastAPI application factory with lifespan, security headers, metrics, and error handlers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Final

from fastapi import FastAPI
from fastapi import Request
from fastapi import Response
from fastapi import status
from fastapi.responses import FileResponse
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from cloud_dss.bootstrap import AppContainer
from cloud_dss.bootstrap import create_container
from cloud_dss.config import Settings
from cloud_dss.domain.exceptions import AuthenticationError
from cloud_dss.domain.exceptions import AuthorizationError
from cloud_dss.domain.exceptions import ConcurrencyError
from cloud_dss.domain.exceptions import ConflictError
from cloud_dss.domain.exceptions import DomainError
from cloud_dss.domain.exceptions import InvariantViolationError
from cloud_dss.domain.exceptions import NotFoundError
from cloud_dss.domain.exceptions import OptimizationError
from cloud_dss.domain.exceptions import ValidationError
from cloud_dss.entrypoints.api.metrics import HTTP_REQUESTS_TOTAL
from cloud_dss.entrypoints.api.routers import auth
from cloud_dss.entrypoints.api.routers import runs
from cloud_dss.entrypoints.api.routers import scenarios
from cloud_dss.entrypoints.api.routers import servers
from cloud_dss.entrypoints.api.routers import system
from cloud_dss.logging_setup import configure_logging
from cloud_dss.logging_setup import get_logger

CSP_HEADER_VALUE: Final[str] = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:;"
)


def _domain_status_code(exc: DomainError) -> int:
    if isinstance(exc, AuthenticationError):
        return status.HTTP_401_UNAUTHORIZED
    if isinstance(exc, AuthorizationError):
        return status.HTTP_403_FORBIDDEN
    if isinstance(exc, NotFoundError):
        return status.HTTP_404_NOT_FOUND
    if isinstance(exc, (ConflictError, ConcurrencyError)):
        return status.HTTP_409_CONFLICT
    if isinstance(exc, (InvariantViolationError, ValidationError, OptimizationError)):
        return status.HTTP_422_UNPROCESSABLE_ENTITY
    return status.HTTP_400_BAD_REQUEST


def create_app(
    settings: Settings | None = None,
    container: AppContainer | None = None,
) -> FastAPI:
    """Create configured FastAPI application instance."""
    resolved_settings = settings if settings is not None else Settings()
    configure_logging("cloud_dss_api")
    is_owned_container = container is None
    active_container = container if container is not None else create_container(resolved_settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        get_logger().info("api_service_started", extra={"app_env": resolved_settings.app_env})
        try:
            yield
        finally:
            if is_owned_container:
                await active_container.close()
            get_logger().info("api_service_stopped")

    app = FastAPI(
        title="Cloud-DSS — СППР подбора облачной инфраструктуры",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.container = active_container

    @app.middleware("http")
    async def security_and_metrics_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", CSP_HEADER_VALUE)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        HTTP_REQUESTS_TOTAL.labels(
            method=request.method,
            path=request.url.path,
            status=str(response.status_code),
        ).inc()
        return response

    @app.exception_handler(DomainError)
    async def handle_domain_error(_request: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(
            status_code=_domain_status_code(exc),
            content={"detail": str(exc), "error_type": type(exc).__name__},
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        get_logger().exception(
            "unhandled_http_exception",
            extra={"path": request.url.path, "method": request.method},
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Внутренняя ошибка сервера"},
        )

    app.include_router(auth.router)
    app.include_router(servers.router)
    app.include_router(scenarios.router)
    app.include_router(runs.router)
    app.include_router(system.router)

    web_dir = Path(__file__).resolve().parent.parent / "web"
    static_dir = web_dir / "static"
    index_html_path = web_dir / "templates" / "index.html"
    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/", include_in_schema=False)
    async def serve_dashboard() -> FileResponse:
        return FileResponse(path=index_html_path, media_type="text/html; charset=utf-8")

    return app
