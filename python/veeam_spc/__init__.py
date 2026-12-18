"""Async client for the VSPC REST API.

Every operation in the VSPC OpenAPI specs is a method named in snake_case::

    async with await VeeamClient.connect("https://vspc:1280", user, password) as vspc:
        jobs = await vspc.job_get_all()
        job = await vspc.job_get_by_id(jobs[0]["id"])

Responses are plain dicts and lists, exactly as the server sends them. The
stubs type them as TypedDicts from ``veeam_spc.models``, so a type checker knows
every key; errors are raised as the exceptions in ``veeam_spc.errors``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from . import _core
from .discovery import DEFAULT_PORTS, RestApiEndpoint, detect_rest_api
from .errors import (
    ApiError,
    ArgumentError,
    AuthError,
    NotInVersionError,
    SessionError,
    TransportError,
    UnsupportedError,
    VeeamError,
)

__all__ = [
    "DEFAULT_PORTS",
    "KNOWN_VERSIONS",
    "ApiError",
    "ArgumentError",
    "AuthError",
    "NotInVersionError",
    "RestApiEndpoint",
    "SessionError",
    "TransportError",
    "UnsupportedError",
    "VeeamClient",
    "VeeamError",
    "detect_rest_api",
    "supports",
]
__version__: str = _core.__version__

KNOWN_VERSIONS: list[str] = _core.known_versions()
_OPS: dict[str, dict[str, Any]] = {op["snake"]: op for op in _core.operations()}


def supports(api_version: str, operation: str, parameter: str | None = None) -> bool:
    """Whether ``api_version`` has ``operation`` and, if given, its ``parameter``.

    Names are snake_case or the operationId; ``parameter`` is a parameter's
    snake_case name or ``"body"`` for the request body. A version newer than any
    this build knows keeps what the newest one had. Useful to check a feature
    before calling it: ``supports("3.6.2", "get_active_ui_proxy_sessions")``.
    """
    return _core.supports(api_version, operation, parameter and parameter.removesuffix("_"))


if TYPE_CHECKING:
    from typing_extensions import Self

    from ._api import Api as _Base
else:
    _Base = object


def _wire_kwargs(op: dict[str, Any], args: tuple, kwargs: dict[str, Any]) -> tuple[dict, Any]:
    """Map Python arguments onto the core's params dict and request body."""
    positional = op["positional"]
    if len(args) > len(positional):
        raise ArgumentError(f"{op['snake']}() takes {len(positional)} positional arguments")
    named = dict(zip(positional, args, strict=False))
    for key, value in kwargs.items():
        if key in named:
            raise ArgumentError(f"{op['snake']}() got multiple values for {key!r}")
        named[key] = value
    body = named.pop("body", None)
    # Parameters that clash with Python keywords (id, type, from, body...) carry a
    # trailing underscore in the stub; the wire name has none.
    params = {k.removesuffix("_"): v for k, v in named.items() if v is not None}
    return params, body


class VeeamClient(_Base):
    """One logged-in VSPC session. Create it with ``await VeeamClient.connect(...)``."""

    def __init__(self, core: _core.Client) -> None:
        self._core = core

    @classmethod
    async def connect(
        cls,
        base_url: str,
        username: str | None = None,
        password: str | None = None,
        *,
        api_key: str | None = None,
        api_version: str | None = None,
        verify_tls: bool = True,
        ca_pem: str | None = None,
        timeout: float = 30.0,
    ) -> VeeamClient:
        """Log in with a username and password, or with an ``api_key``.

        Without ``api_version`` the server's release (from ``/about``) picks the API version.
        """
        core = await _core.Client.connect(
            base_url,
            username,
            password,
            api_key=api_key,
            api_version=api_version,
            verify_tls=verify_tls,
            ca_pem=ca_pem,
            timeout=timeout,
        )
        return cls(core)

    @property
    def api_version(self) -> str:
        return self._core.api_version

    async def call(self, operation: str, params: dict[str, Any] | None = None, body: Any = None) -> Any:
        """Call an operation by its OpenAPI operationId (or snake_case name)."""
        return await self._core.call(operation, params, body)

    async def call_all(self, operation: str, params: dict[str, Any] | None = None) -> list[Any]:
        """Every item of every page of a paginated operation."""
        return await self._core.call_all(operation, params)

    async def logout(self) -> None:
        await self._core.logout()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.logout()

    def __getattr__(self, name: str) -> Any:
        core = self._core
        if (op := _OPS.get(name)) is not None:
            one: dict[str, Any] = op

            async def method(*args: Any, **kwargs: Any) -> Any:
                params, body = _wire_kwargs(one, args, kwargs)
                return await core.call(one["id"], params, body)

        elif name.endswith("_all") and (op := _OPS.get(name[:-4])) is not None and op["paginated"]:
            paged: dict[str, Any] = op

            async def method(*args: Any, **kwargs: Any) -> Any:
                params, _ = _wire_kwargs(paged, args, kwargs)
                return await core.call_all(paged["id"], params)

        else:
            raise AttributeError(f"{type(self).__name__!r} has no operation {name!r}")
        method.__name__ = name
        method.__qualname__ = f"VeeamClient.{name}"
        return method

    def __dir__(self) -> list[str]:
        names = set(super().__dir__()) | set(_OPS)
        names |= {f"{n}_all" for n, op in _OPS.items() if op["paginated"]}
        return sorted(names)

    def __repr__(self) -> str:
        return f"<VeeamClient api_version={self.api_version}>"
