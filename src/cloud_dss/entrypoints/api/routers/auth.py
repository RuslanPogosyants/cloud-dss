"""Authentication, session, and user profile endpoints."""

from __future__ import annotations

import asyncio
from uuid import UUID

from fastapi import APIRouter
from fastapi import Request
from fastapi import Response
from fastapi import status

from cloud_dss.domain.commands import RegisterUserCommand
from cloud_dss.domain.commands import UpdateProfileCommand
from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.exceptions import AuthenticationError
from cloud_dss.domain.exceptions import NotFoundError
from cloud_dss.entrypoints.api.csrf import AUTH_COOKIE_NAME
from cloud_dss.entrypoints.api.csrf import enforce_csrf_for_cookie_mutation
from cloud_dss.entrypoints.api.dependencies import ContainerDep
from cloud_dss.entrypoints.api.dependencies import CurrentActorDep
from cloud_dss.entrypoints.api.dependencies import OptionalActorDep
from cloud_dss.entrypoints.api.dependencies import extract_raw_token
from cloud_dss.entrypoints.api.dependencies import token_revocation_key
from cloud_dss.entrypoints.api.schemas import LoginRequest
from cloud_dss.entrypoints.api.schemas import RegisterRequest
from cloud_dss.entrypoints.api.schemas import UpdateProfileRequest
from cloud_dss.service_layer.views import get_user_view

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _set_auth_cookie(response: Response, token: str, *, is_secure: bool, ttl_hours: int) -> None:
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        max_age=ttl_hours * 3600,
        path="/",
    )


@router.get("/session")
async def get_session(
    actor: OptionalActorDep,
    container: ContainerDep,
) -> dict[str, object]:
    """Always return 200 indicating whether the visitor has an active session."""
    if actor is None:
        return {"authenticated": False, "user": None}
    user = await get_user_view(container.db_engine, actor.user_id)
    if user is None:
        return {"authenticated": False, "user": None}
    return {"authenticated": True, "user": user}


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register(
    body: RegisterRequest,
    response: Response,
    container: ContainerDep,
) -> dict[str, object]:
    """Register a new analyst account and issue an authenticated session."""
    user_id = await container.api_bus.handle_command(
        RegisterUserCommand(
            email=body.email,
            plain_password=body.password,
            full_name=body.full_name,
        )
    )
    if not isinstance(user_id, UUID):
        raise RuntimeError("RegisterUserCommand did not return UUID")
    token = container.token_service.create_access_token(user_id, UserRole.ANALYST)
    _set_auth_cookie(
        response,
        token,
        is_secure=container.settings.cookie_secure,
        ttl_hours=container.settings.jwt_ttl_hours,
    )
    user = await get_user_view(container.db_engine, user_id)
    return {"user": user, "access_token": token}


@router.post("/login")
async def login(
    body: LoginRequest,
    response: Response,
    container: ContainerDep,
) -> dict[str, object]:
    """Authenticate an existing user with Argon2id verification."""
    async with container.uow_factory() as uow:
        user = await uow.users.get_by_email(body.email)
    if user is None:
        raise AuthenticationError("Неверный email или пароль")
    is_valid = await asyncio.to_thread(
        container.password_hasher.verify_password,
        body.password,
        user.password_hash,
    )
    if not is_valid:
        raise AuthenticationError("Неверный email или пароль")
    token = container.token_service.create_access_token(user.id, user.role)
    _set_auth_cookie(
        response,
        token,
        is_secure=container.settings.cookie_secure,
        ttl_hours=container.settings.jwt_ttl_hours,
    )
    user_view = await get_user_view(container.db_engine, user.id)
    return {"user": user_view, "access_token": token}


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    container: ContainerDep,
) -> dict[str, object]:
    """Clear auth cookie and revoke active JWT in Redis."""
    enforce_csrf_for_cookie_mutation(request, container.settings.allowed_origins_list)
    raw_token = extract_raw_token(request)
    if raw_token is not None:
        ttl_seconds = container.settings.jwt_ttl_hours * 3600
        await container.redis_client.set(token_revocation_key(raw_token), "1", ex=ttl_seconds)
    response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")
    return {"status": "logged_out"}


@router.get("/me")
async def get_me(
    actor: CurrentActorDep,
    container: ContainerDep,
) -> dict[str, object]:
    """Return authenticated user profile."""
    user = await get_user_view(container.db_engine, actor.user_id)
    if user is None:
        raise NotFoundError("Пользователь не найден")
    return user


@router.patch("/me")
async def update_me(
    body: UpdateProfileRequest,
    actor: CurrentActorDep,
    container: ContainerDep,
) -> dict[str, object]:
    """Update authenticated user's name and default solver preferences."""
    await container.api_bus.handle_command(
        UpdateProfileCommand(
            user_id=actor.user_id,
            full_name=body.full_name,
            default_normalization=body.default_normalization,
            default_mode=body.default_mode,
        )
    )
    user = await get_user_view(container.db_engine, actor.user_id)
    if user is None:
        raise NotFoundError("Пользователь не найден")
    return user
