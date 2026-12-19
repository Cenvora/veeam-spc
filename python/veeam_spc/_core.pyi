# Type stub for the compiled Rust extension (crates/veeam-spc-py).

from typing import Any

__version__: str

class Client:
    @staticmethod
    async def connect(
        base_url: str,
        username: str | None = None,
        password: str | None = None,
        *,
        api_key: str | None = None,
        api_version: str | None = None,
        verify_tls: bool = True,
        ca_pem: str | None = None,
        timeout: float = 30.0,
        follow_redirects: bool = False,
        max_response_bytes: int = 16777216,
    ) -> Client: ...
    @property
    def api_version(self) -> str: ...
    async def call(self, op: str, params: dict[str, Any] | None = None, body: Any = None) -> Any: ...
    async def call_all(self, op: str, params: dict[str, Any] | None = None) -> list[Any]: ...
    async def call_json(self, op: str, params: dict[str, Any] | None = None, body: Any = None) -> bytes: ...
    async def call_all_json(self, op: str, params: dict[str, Any] | None = None) -> bytes: ...
    async def logout(self) -> None: ...

def known_versions() -> list[str]: ...
def operations() -> list[dict[str, Any]]: ...
def supports(api_version: str, operation: str, parameter: str | None = None) -> bool: ...
async def detect_rest_api(
    host: str,
    *,
    ports: list[int] | None = None,
    verify_tls: bool = True,
    ca_pem: str | None = None,
    timeout: float = 8.0,
) -> int | None: ...
