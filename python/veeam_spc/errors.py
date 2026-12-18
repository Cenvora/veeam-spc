"""Exceptions raised by veeam_spc. All derive from VeeamError."""

from __future__ import annotations

from typing import Any


class VeeamError(Exception):
    """Base class for every error the SDK raises."""


class ArgumentError(VeeamError, TypeError):
    """Unknown operation or parameter, or a missing required argument."""


class NotInVersionError(VeeamError):
    """The operation or parameter needs a newer API version than the server speaks."""


class UnsupportedError(VeeamError):
    """The operation exists but this SDK cannot call it yet (binary or multipart)."""


class TransportError(VeeamError):
    """The server could not be reached, or its API version could not be detected."""


class AuthError(VeeamError, PermissionError):
    """Login or token refresh was rejected."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


class SessionError(VeeamError, PermissionError):
    """The server rejected a request even after a fresh login (session revoked)."""

    def __init__(self, message: str, status: int = 401) -> None:
        super().__init__(message)
        self.status = status


class ApiError(VeeamError):
    """The server answered with an error status.

    ``message`` is the server's own message (``str(err)`` adds the status and code), and
    ``body`` the decoded response body, or ``None`` when it was not JSON. Some endpoints send
    data with an error status: ``/Health`` answers 503 with its health report.
    """

    def __init__(
        self,
        text: str,
        status: int,
        code: str,
        message: str | None = None,
        body: Any = None,
    ) -> None:
        super().__init__(text)
        self.status = status
        self.code = code
        self.message = text if message is None else message
        self.body = body
