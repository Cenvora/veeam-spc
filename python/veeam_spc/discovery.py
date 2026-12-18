"""Find a VSPC server's REST API before logging in.

Best effort: returns ``None`` when nothing answers, and raises only for bad
arguments (``ArgumentError``). The API version is picked at login, from the
server's release, because VSPC's ``/about`` needs a token.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

from . import _core

DEFAULT_PORTS: tuple[int, ...] = (1280,)
"""VSPC serves its REST API on 1280 unless changed at install."""


class RestApiEndpoint(NamedTuple):
    """Where the REST API answered."""

    port: int

    @property
    def base_url_suffix(self) -> str:
        """``":{port}"``, to append to ``https://host``."""
        return f":{self.port}"


async def detect_rest_api(
    host: str,
    *,
    ports: Sequence[int] = DEFAULT_PORTS,
    verify_tls: bool = True,
    ca_pem: str | None = None,
    timeout: float = 8.0,
) -> RestApiEndpoint | None:
    """Probe ``ports`` on ``host`` at once; the earliest port that answers wins."""
    port = await _core.detect_rest_api(host, ports=list(ports), verify_tls=verify_tls, ca_pem=ca_pem, timeout=timeout)
    return RestApiEndpoint(port) if port is not None else None
