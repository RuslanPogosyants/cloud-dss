"""Password hashing (Argon2id) and JWT authentication adapters."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Final
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError
from argon2.exceptions import VerificationError
from argon2.exceptions import VerifyMismatchError

from cloud_dss.domain.enums import UserRole
from cloud_dss.domain.exceptions import AuthenticationError
from cloud_dss.domain.value_objects import TokenPayload

JWT_ALGORITHM: Final[str] = "HS256"


class Argon2PasswordHasher:
    """Password hashing adapter backed by argon2-cffi (Argon2id)."""

    def __init__(self) -> None:
        self._hasher = PasswordHasher()

    def hash_password(self, plain_password: str) -> str:
        return self._hasher.hash(plain_password)

    def verify_password(self, plain_password: str, password_hash: str) -> bool:
        try:
            return self._hasher.verify(password_hash, plain_password)
        except (VerifyMismatchError, InvalidHashError, VerificationError):
            return False


class JwtTokenService:
    """JWT HS256 token issuance and verification adapter."""

    def __init__(self, secret: str, ttl_hours: int = 24) -> None:
        self._secret = secret
        self._ttl_hours = ttl_hours

    def create_access_token(self, user_id: UUID, role: UserRole) -> str:
        now = datetime.now(UTC)
        payload = {
            "sub": str(user_id),
            "role": role.value,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(hours=self._ttl_hours)).timestamp()),
        }
        return jwt.encode(payload, self._secret, algorithm=JWT_ALGORITHM)

    def decode_access_token(self, token: str) -> TokenPayload:
        try:
            decoded = jwt.decode(token, self._secret, algorithms=[JWT_ALGORITHM])
        except jwt.PyJWTError as exc:
            raise AuthenticationError("Недействительный или просроченный токен авторизации") from exc
        if not isinstance(decoded, dict):
            raise AuthenticationError("Некорректный формат токена")
        sub = decoded.get("sub")
        role_raw = decoded.get("role")
        if not isinstance(sub, str) or not isinstance(role_raw, str):
            raise AuthenticationError("Отсутствуют обязательные claims токена")
        try:
            return TokenPayload(user_id=UUID(sub), role=UserRole(role_raw))
        except ValueError as exc:
            raise AuthenticationError("Некорректные данные пользователя в токене") from exc
