"""FastAPI dependency injection helpers for Auth, RBAC, CSRF, and AppContainer."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Annotated
from typing import Final
from uuid import UUID

from fastapi import Depends
from fastapi import Request

from cloud_dss.bootstrap import AppContainer
from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.exceptions import AuthenticationError
from cloud_dss.domain.exceptions import AuthorizationError
from cloud_dss.entrypoints.api.csrf import AUTH_COOKIE_NAME
from cloud_dss.entrypoints.api.csrf import enforce_csrf_for_cookie_mutation

REVOKED_TOKEN_PREFIX: Final[str] = "revoked_jwt:"


@dataclass(frozen=True, slots=True)
class AuthenticatedActor:
    """Resolved identity and role extracted from a valid, non-revoked JWT."""

    user_id: UUID
    role: UserRole
    raw_token: str


def token_revocation_key(raw_token: str) -> str:
    """Compute deterministic Redis key for a revoked JWT."""
    digest = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    return f"{REVOKED_TOKEN_PREFIX}{digest}"


def get_container(request: Request) -> AppContainer:
    """Retrieve the AppContainer bound to FastAPI application state."""
    container: AppContainer = request.app.state.container
    return container


def extract_raw_token(request: Request) -> str | None:
    """Extract JWT from Authorization Bearer header or HttpOnly cookie."""
    auth_header = request.headers.get("authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    cookie_token = request.cookies.get(AUTH_COOKIE_NAME)
    if cookie_token:
        return cookie_token
    return None


ContainerDep = Annotated[AppContainer, Depends(get_container)]


async def verify_csrf(
    request: Request,
    container: ContainerDep,
) -> None:
    """Validate CSRF headers for cookie-authenticated mutations."""
    enforce_csrf_for_cookie_mutation(request, container.settings.allowed_origins_list)


async def get_optional_actor(
    request: Request,
    container: ContainerDep,
) -> AuthenticatedActor | None:
    """Return authenticated actor or None for guest requests (used by /auth/session)."""
    raw_token = extract_raw_token(request)
    if raw_token is None:
        return None
    try:
        payload = container.token_service.decode_access_token(raw_token)
    except AuthenticationError:
        return None
    is_revoked = await container.redis_client.exists(token_revocation_key(raw_token))
    if is_revoked:
        return None
    return AuthenticatedActor(user_id=payload.user_id, role=payload.role, raw_token=raw_token)


async def get_current_actor(
    request: Request,
    container: ContainerDep,
) -> AuthenticatedActor:
    """Require valid non-revoked authentication or raise AuthenticationError (401)."""
    enforce_csrf_for_cookie_mutation(request, container.settings.allowed_origins_list)
    raw_token = extract_raw_token(request)
    if raw_token is None:
        raise AuthenticationError("Требуется авторизация")
    payload = container.token_service.decode_access_token(raw_token)
    is_revoked = await container.redis_client.exists(token_revocation_key(raw_token))
    if is_revoked:
        raise AuthenticationError("Сессия завершена, выполните вход повторно")
    return AuthenticatedActor(user_id=payload.user_id, role=payload.role, raw_token=raw_token)


CurrentActorDep = Annotated[AuthenticatedActor, Depends(get_current_actor)]
OptionalActorDep = Annotated[AuthenticatedActor | None, Depends(get_optional_actor)]


async def require_admin_actor(actor: CurrentActorDep) -> AuthenticatedActor:
    """Require admin role or raise AuthorizationError (403)."""
    if actor.role != UserRole.ADMIN:
        raise AuthorizationError("Операция доступна только администратору")
    return actor


AdminActorDep = Annotated[AuthenticatedActor, Depends(require_admin_actor)]
