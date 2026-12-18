"""Find a VSPC server's REST API and the API version to talk to it with.

Best effort: returns ``None`` when nothing answers, and raises only for bad
arguments (``ArgumentError``). Each console release serves exactly one REST API
version (``SERVER_TO_API_VERSION``). VSPC's ``/about`` needs a token, so
``detect_server_version`` and ``detect_api_version`` log in first; ``VeeamClient``
does the same by itself when no ``api_version`` is given.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from typing import Any, NamedTuple

from . import _core

_LOGGER = logging.getLogger(__name__)

DEFAULT_PORTS: tuple[int, ...] = (1280,)
"""VSPC serves its REST API on 1280 unless changed at install."""

SERVER_TO_API_VERSION = {
    "8.1": "3.5.1",
    "9.0": "3.6",
    "9.1": "3.6.1",
    "9.2": "3.6.2",
    "9.3": "3.7",
    "9.4": "3.8",
}
"""Console release (major.minor) to the REST API version it serves."""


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


def _version_key(version: Any) -> tuple[int, ...] | None:
    """Parse a dotted version into comparable integers, or None if it is not one."""
    try:
        return tuple(int(part) for part in str(version).strip().split("."))
    except (AttributeError, TypeError, ValueError):
        return None


def newest_first(versions: Iterable[str]) -> list[str]:
    """Order API versions newest first, dropping any that do not parse.

    Compares the numbers, so "3.10" sorts above "3.6" and "3.6" below "3.6.1".
    """
    ranked = [(key, version) for version in versions if (key := _version_key(version))]
    width = max((len(key) for key, _ in ranked), default=0)
    ranked.sort(key=lambda entry: entry[0] + (0,) * (width - len(entry[0])), reverse=True)
    return [version for _, version in ranked]


def oldest_first(versions: Iterable[str]) -> list[str]:
    """Order API versions oldest first. See ``newest_first``."""
    return list(reversed(newest_first(versions)))


def api_version_for_server(server_version: Any, versions: Sequence[str] | None = None) -> str | None:
    """Map a console's ``serverVersion`` (e.g. "9.2.0.32907") to its API version.

    A console newer than every entry of ``SERVER_TO_API_VERSION`` maps to the newest API
    version (VSPC keeps older ``X-Client-Version`` values working); one older than the oldest
    entry gets None. ``versions`` narrows the answer to API versions the caller accepts
    (default: every version this build speaks).
    """
    reported = _version_key(server_version)
    if not reported:
        return None
    supported = set(_core.known_versions() if versions is None else versions)
    known = sorted(
        (key, api)
        for server, api in SERVER_TO_API_VERSION.items()
        if api in supported and (key := _version_key(server))
    )
    if not known:
        return None
    depth = max(len(key) for key, _ in known)
    trimmed = reported[:depth] + (0,) * max(0, depth - len(reported))
    match = None
    for key, api in known:
        if trimmed >= key + (0,) * (depth - len(key)):
            match = api
    if match is None:
        _LOGGER.debug("Console version %s is older than the oldest supported console", server_version)
    return match


async def detect_server_version(
    host: str,
    *,
    username: str | None = None,
    password: str | None = None,
    token: str | None = None,
    verify_ssl: bool = True,
    client: Any | None = None,
) -> str | None:
    """The console's own version string from ``/about``, or None if it could not be read.

    Logs in with the oldest API version (every release accepts it) unless ``client``, a
    connected ``VeeamClient``, is given to reuse.
    """
    owns_client = client is None
    if owns_client:
        from . import VeeamClient

        try:
            client = VeeamClient(
                host,
                oldest_first(_core.known_versions())[0],
                verify_ssl,
                username=username,
                password=password,
                token=token,
            )
            await client.connect()
        except Exception as err:
            _LOGGER.debug("Could not log in to %s to read its version: %s", host, err)
            return None
    try:
        about = await client.call_raw("GetAboutInformation")
    except Exception as err:
        _LOGGER.debug("Could not read /about from %s: %s", host, err)
        return None
    finally:
        if owns_client:
            try:
                await client.logout()
            except Exception as err:
                _LOGGER.debug("Could not close the detection client: %s", err)
    data = about.get("data") if isinstance(about, dict) else None
    server_version = data.get("serverVersion") if isinstance(data, dict) else None
    if not isinstance(server_version, str) or not server_version.strip():
        _LOGGER.debug("%s did not report a server version", host)
        return None
    return server_version.strip()


async def detect_api_version(
    host: str,
    *,
    username: str | None = None,
    password: str | None = None,
    token: str | None = None,
    verify_ssl: bool = True,
    versions: Sequence[str] | None = None,
    client: Any | None = None,
) -> str | None:
    """The API version to talk to this console with, or None.

    Reads the console's version (``detect_server_version``) and maps it through
    ``SERVER_TO_API_VERSION``; ``versions`` narrows the answer.
    """
    server_version = await detect_server_version(
        host, username=username, password=password, token=token, verify_ssl=verify_ssl, client=client
    )
    if server_version is None:
        return None
    return api_version_for_server(server_version, versions=versions)


__all__ = [
    "DEFAULT_PORTS",
    "SERVER_TO_API_VERSION",
    "RestApiEndpoint",
    "api_version_for_server",
    "detect_api_version",
    "detect_rest_api",
    "detect_server_version",
    "newest_first",
    "oldest_first",
]
