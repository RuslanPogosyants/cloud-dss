"""Domain-specific exception hierarchy."""

from __future__ import annotations


class DomainError(Exception):
    """Base exception for all Cloud-DSS domain errors."""


class InvariantViolationError(DomainError):
    """Raised when an entity or value object invariant is violated."""


class ValidationError(DomainError):
    """Raised when input semantics fail domain validation."""


class ConcurrencyError(DomainError):
    """Raised when optimistic locking detects a stale aggregate version."""


class NotFoundError(DomainError):
    """Raised when a requested aggregate or entity does not exist."""


class ConflictError(DomainError):
    """Raised on uniqueness conflicts (e.g., duplicate user email)."""


class AuthenticationError(DomainError):
    """Raised when credentials or tokens are invalid or expired."""


class AuthorizationError(DomainError):
    """Raised when a user lacks permission or ownership for a resource."""


class OptimizationError(DomainError):
    """Raised when the optimization engine encounters a solver failure."""
