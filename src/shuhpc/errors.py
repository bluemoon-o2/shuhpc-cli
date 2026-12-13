"""Unified exceptions and exit codes."""

from __future__ import annotations


class ShuhpcError(Exception):
    """Base class for CLI business exceptions."""

    exit_code = 1

    def __init__(self, message: str, exit_code: int | None = None) -> None:
        super().__init__(message)
        if exit_code is not None:
            self.exit_code = exit_code


class AuthError(ShuhpcError):
    """Not logged in / credentials invalid."""

    exit_code = 2


class LoginError(AuthError):
    """Login failed (browser login incomplete or credentials invalid)."""

    exit_code = 3


class NotFoundError(ShuhpcError):
    """Resource not found."""

    exit_code = 4


class APIError(ShuhpcError):
    """Platform API returned an error."""

    exit_code = 1

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class ConfigError(ShuhpcError):
    """Config file error."""

    exit_code = 5


class ConfirmationRefusedError(ShuhpcError):
    """A destructive operation was refused because confirmation is impossible."""

    exit_code = 7


class UserCancelledError(ShuhpcError):
    """The user explicitly declined a destructive operation."""

    exit_code = 8
