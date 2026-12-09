"""CSRF defense-in-depth validation for cookie-authenticated HTTP mutations."""

from __future__ import annotations

from typing import Final
from urllib.parse import urlparse

from fastapi import Request

from cloud_dss.domain.exceptions import AuthorizationError

MUTATION_METHODS: Final[frozenset[str]] = frozenset({"POST", "PATCH", "PUT", "DELETE"})
AUTH_COOKIE_NAME: Final[str] = "access_token"


def _origin_matches(candidate: str, allowed_origins: list[str], request_origin: str) -> bool:
    parsed = urlparse(candidate)
    if not parsed.scheme or not parsed.netloc:
        return False
    normalized = f"{parsed.scheme}://{parsed.netloc}".lower()
    if normalized == request_origin.lower():
        return True
    return any(normalized == origin.rstrip("/").lower() for origin in allowed_origins)


def enforce_csrf_for_cookie_mutation(request: Request, allowed_origins: list[str]) -> None:
    """Require valid Origin/Referer or X-Requested-With on cookie-authenticated mutations."""
    if request.method.upper() not in MUTATION_METHODS:
        return
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        return
    if AUTH_COOKIE_NAME not in request.cookies:
        return

    if request.headers.get("x-requested-with", "").lower() == "xmlhttprequest":
        return

    request_origin = f"{request.url.scheme}://{request.url.netloc}"
    origin = request.headers.get("origin")
    if origin and _origin_matches(origin, allowed_origins, request_origin):
        return

    referer = request.headers.get("referer")
    if referer and _origin_matches(referer, allowed_origins, request_origin):
        return

    raise AuthorizationError("CSRF validation failed for cookie-authenticated mutation")
