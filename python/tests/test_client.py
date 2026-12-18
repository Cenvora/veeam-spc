"""The Python wrapper against a stdlib mock of the VSPC REST API."""

from __future__ import annotations

import importlib
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlparse

import pytest
import veeam_spc
from veeam_spc import ApiError, ArgumentError, AuthError, NotInVersionError, SessionError, VeeamClient, models

COMPANIES = [{"instanceUid": f"00000000-0000-0000-0000-00000000000{i}", "name": f"company {i}"} for i in range(5)]
C0, C1, C2 = (c["instanceUid"] for c in COMPANIES[:3])
NEW = "00000000-0000-0000-0000-0000000000aa"
MISSING = "00000000-0000-0000-0000-000000000042"
REVOKED = "revoked"  # a company the mock answers with 401 even after a fresh login
API_KEY = "key-1"


def failure(code: int, message: str) -> dict:
    return {"data": None, "errors": [{"message": message, "type": "error", "code": code}]}


class Handler(BaseHTTPRequestHandler):
    log: ClassVar[list[tuple[str, str, dict, str]]] = []

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002  # keep pytest output quiet
        pass

    def _send(self, status: int, body: object | None = None) -> None:
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authed(self) -> bool:
        if self.headers.get("Authorization") in ("Bearer t1", f"Bearer {API_KEY}"):
            return True
        self._send(401, failure(1000, "not authenticated"))
        return False

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length).decode()
        self.log.append(("POST", self.path, dict(self.headers), body))
        if self.path == "/api/v3/token":
            form = parse_qs(body)
            if form.get("password") == ["pw"]:
                self._send(
                    200, {"access_token": "t1", "refresh_token": "r1", "token_type": "bearer", "expires_in": 3600}
                )
            else:
                self._send(400, {"error": "invalid_grant", "error_description": "bad credentials"})
        elif self.path.startswith("/api/v3/organizations/companies") and self._authed():
            self._send(200, {"data": {"instanceUid": NEW, **json.loads(body)}})
        elif not self.path.startswith("/api/v3/organizations/companies"):
            self._send(404, failure(404, "no route"))

    def do_DELETE(self) -> None:
        self.log.append(("DELETE", self.path, dict(self.headers), ""))
        if self._authed():
            self._send(200, {"data": None})

    def do_GET(self) -> None:
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        self.log.append(("GET", self.path, dict(self.headers), ""))
        if url.path == f"/api/v3/organizations/companies/{REVOKED}":
            self._send(401, failure(1000, "session revoked"))
        elif not self._authed():
            return
        elif url.path == "/api/v3/about":
            self._send(200, {"data": {"serverVersion": "9.2.0.32907"}})
        elif url.path == "/api/v3/organizations/companies":
            offset, limit = int(q.get("offset", 0)), min(int(q.get("limit", 100)), 2)  # server caps pages at 2
            page = COMPANIES[offset : offset + limit]
            meta = {"pagingInfo": {"total": len(COMPANIES), "count": len(page), "offset": offset}}
            self._send(200, {"data": page, "meta": meta})
        elif url.path.startswith("/api/v3/organizations/companies/"):
            uid = url.path.rsplit("/", 1)[1]
            company = next((c for c in COMPANIES if c["instanceUid"] == uid), None)
            if company:
                self._send(200, {"data": company})
            else:
                self._send(404, failure(1040, f"company {uid} not found"))
        else:
            self._send(404, failure(404, "no route"))


@pytest.fixture
def server():
    Handler.log = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


async def connect(url: str, version: str = "3.7") -> VeeamClient:
    return await VeeamClient(url, version, username="svc", password="pw").connect()


def test_module_metadata():
    assert veeam_spc.KNOWN_VERSIONS == ["3.5.1", "3.6", "3.6.1", "3.6.2", "3.7", "3.8"]
    assert "get_companies_all" in dir(VeeamClient("vspc", username="u", password="p"))
    with pytest.raises(ValueError, match=r"9\.9"):
        VeeamClient("vspc", "9.9", username="u", password="p")


def test_0x_constructor_signature():
    # 0.x: (host, api_version, verify_ssl, username, password, token, timeout)
    client = VeeamClient("https://vspc:1280/api/v3/", "3.7", False, "u", "p", None, 12.0)
    assert client.api_version == "3.7"
    assert client.timeout == 12.0
    assert client.host == "https://vspc:1280"
    assert VeeamClient._normalize_host("https://vspc/api") == "https://vspc"
    with pytest.raises(ValueError, match="either 'token' or both"):
        VeeamClient("vspc", "3.7", username="u")
    from veeam_spc.client import VeeamAuthenticationError
    from veeam_spc.versions import VERSION_TO_PACKAGE

    assert VeeamAuthenticationError is AuthError
    assert issubclass(VeeamAuthenticationError, PermissionError)
    assert VERSION_TO_PACKAGE["3.6.2"] == "veeam_spc.v3_6_2"


def test_supports_tracks_operation_and_parameter_versions():
    assert veeam_spc.supports("3.5.1", "get_company_permissions")
    assert not veeam_spc.supports("3.7", "GetCompanyPermissions")
    assert veeam_spc.supports("3.7", "get_active_ui_proxy_sessions")
    assert not veeam_spc.supports("3.6.2", "get_active_ui_proxy_sessions")
    assert veeam_spc.supports("3.7", "get_companies", "limit")
    assert not veeam_spc.supports("3.7", "get_companies", "no_such_param")
    assert not veeam_spc.supports("3.7", "no_such_operation")


def test_supports_tracks_which_operations_take_a_body():
    assert veeam_spc.supports("3.7", "create_company", "body")
    assert not veeam_spc.supports("3.7", "get_companies", "body")


async def test_login_is_a_form_password_grant(server):
    await connect(server)
    method, path, headers, body = Handler.log[0]
    assert (method, path) == ("POST", "/api/v3/token")
    assert headers["content-type"].startswith("application/x-www-form-urlencoded")
    assert parse_qs(body) == {"grant_type": ["password"], "username": ["svc"], "password": ["pw"]}


async def test_bad_password_is_auth_error(server):
    with pytest.raises(AuthError):
        await VeeamClient(server, "3.7", username="svc", password="wrong").connect()


async def test_token_skips_login(server):
    vspc = await VeeamClient(server, "3.7", token=API_KEY).connect()
    company = (await vspc.get_company(C1)).data
    assert company is not None
    assert company.name == "company 1"
    assert [e[1] for e in Handler.log] == [f"/api/v3/organizations/companies/{C1}"]
    assert Handler.log[0][2]["authorization"] == f"Bearer {API_KEY}"


async def test_snake_case_methods_and_positional_path_param(server):
    vspc = await connect(server)
    assert vspc.api_version == "3.7"
    company = await vspc.get_company(C2)
    assert isinstance(company, models.GetCompanyResponse200)
    assert isinstance(company.data, models.Company)
    assert (company.data.instance_uid, company.data.name) == (uuid.UUID(C2), "company 2")
    assert company.to_dict() == {"data": COMPANIES[2]}
    method, path, headers, _ = Handler.log[-1]
    assert (method, path) == ("GET", f"/api/v3/organizations/companies/{C2}")
    assert headers["authorization"] == "Bearer t1"
    assert headers["x-client-version"] == "3.7"


async def test_all_variant_follows_pagination(server):
    vspc = await connect(server)
    companies = await vspc.get_companies_all(filter_='[{"property":"name","operation":"contains","value":"c"}]')
    assert all(isinstance(c, models.Company) for c in companies)
    assert [c.to_dict() for c in companies] == COMPANIES
    first = parse_qs(urlparse(Handler.log[1][1]).query)
    assert "filter" in first
    assert len([e for e in Handler.log if e[1].startswith("/api/v3/organizations/companies?")]) == 3


async def test_body_keyword(server):
    vspc = await connect(server)
    req = models.CompanyInput.from_dict({"organizationInput": {"name": "acme"}})
    created = await vspc.create_company(body=req)
    assert isinstance(created, models.CreateCompanyResponse200)
    assert created.data is not None
    assert created.data.instance_uid == uuid.UUID(NEW)
    assert created.data["organizationInput"] == {"name": "acme"}
    assert json.loads(Handler.log[-1][3]) == {"organizationInput": {"name": "acme"}}
    raw = await vspc.call_raw("create_company", body={"organizationInput": {"name": "raw"}})
    assert raw["data"]["organizationInput"] == {"name": "raw"}
    assert Handler.log[-1][:2] == ("POST", "/api/v3/organizations/companies")


async def test_required_query_param(server):
    vspc = await connect(server)
    await vspc.delete_company(C1, True)
    method, path, _, _ = Handler.log[-1]
    assert method == "DELETE"
    assert parse_qs(urlparse(path).query) == {"removeAllAgents": ["true"]}


async def test_api_error_carries_status_and_code(server):
    vspc = await connect(server)
    with pytest.raises(ApiError) as exc:
        await vspc.get_company(MISSING)
    assert exc.value.status == 404
    assert exc.value.code == "1040"
    assert exc.value.message == f"company {MISSING} not found"
    assert exc.value.body == failure(1040, f"company {MISSING} not found")


async def test_operation_not_in_server_version(server):
    vspc = await connect(server, "3.6.2")
    calls = len(Handler.log)
    with pytest.raises(NotInVersionError):
        await vspc.get_active_ui_proxy_sessions()
    assert len(Handler.log) == calls  # refused before any request


async def test_argument_errors(server):
    vspc = await connect(server)
    with pytest.raises(ArgumentError):
        await vspc.get_company()  # ty: ignore[missing-argument]
    with pytest.raises(ArgumentError):
        await vspc.get_company("a", "b")  # ty: ignore[too-many-positional-arguments]
    with pytest.raises(AttributeError):
        vspc.not_an_operation  # noqa: B018


async def test_context_manager_logs_out_locally(server):
    async with await connect(server) as vspc:
        await vspc.get_company(C0)
        calls = len(Handler.log)
    assert len(Handler.log) == calls  # VSPC has no revoke endpoint: logging out sent nothing
    await vspc.get_company(C0)  # the token was forgotten, so this logs in again
    assert [path for _, path, *_ in Handler.log[calls:]] == ["/api/v3/token", f"/api/v3/organizations/companies/{C0}"]


async def test_detect_rest_api_none_and_endpoint_shape():
    assert await veeam_spc.detect_rest_api("127.0.0.1", ports=[9], timeout=2) is None
    ep = veeam_spc.RestApiEndpoint(1280)
    assert ep.base_url_suffix == ":1280" and ep.port == 1280
    assert veeam_spc.DEFAULT_PORTS == (1280,)
    with pytest.raises(ArgumentError):
        await veeam_spc.detect_rest_api("vspc/x")


async def test_connect_maps_server_release_to_api_version(server):
    async with VeeamClient(server, username="svc", password="pw", timeout=5.5) as vspc:
        await vspc.connect()
        assert vspc.api_version == "3.6.2"  # VSPC 9.2


async def test_0x_discovery(server):
    from veeam_spc import discovery

    assert discovery.newest_first(["3.6", "3.10", "3.6.1"]) == ["3.10", "3.6.1", "3.6"]
    assert discovery.oldest_first(["3.7", "3.5.1"]) == ["3.5.1", "3.7"]
    assert discovery.api_version_for_server("9.2.0.32907") == "3.6.2"
    assert discovery.api_version_for_server("9.4.1.100") == "3.8"
    assert discovery.api_version_for_server("10.0") == "3.8"
    assert discovery.api_version_for_server("8.0") is None
    assert await discovery.detect_server_version(server, username="svc", password="pw") == "9.2.0.32907"
    assert await discovery.detect_api_version(server, token=API_KEY) == "3.6.2"
    assert await discovery.detect_api_version(server, username="svc", password="wrong") is None


async def test_second_401_is_session_error(server):
    vspc = await connect(server)
    with pytest.raises(SessionError) as exc:
        await vspc.get_company(REVOKED)
    assert isinstance(exc.value, PermissionError)
    assert exc.value.status == 401
    assert issubclass(veeam_spc.AuthError, PermissionError)


def test_supports_keeps_newest_operations_on_newer_servers():
    # Matches the core: a server newer than the newest spec keeps what that spec had.
    assert veeam_spc.supports("3.8", "get_active_ui_proxy_sessions")
    assert not veeam_spc.supports("3.8", "get_company_permissions")


def test_supports_compares_versions_numerically_and_rejects_junk():
    assert veeam_spc.supports("v3.6.1", "get_about_information")
    assert veeam_spc.supports("3.6.0", "get_about_information")
    assert not veeam_spc.supports("latest", "get_about_information")


def test_0x_import_paths():
    # Served by a meta-path finder, so type checkers cannot see them: import by name.
    v = "veeam_spc.v3_7"
    companies = importlib.import_module(f"{v}.api.companies").get_companies
    assert callable(companies.asyncio)
    assert importlib.import_module(f"{v}.models").Company is models.Company
    assert importlib.import_module(f"{v}.models.company").Company is models.Company
    assert issubclass(importlib.import_module(f"{v}.errors").UnexpectedStatus, ApiError)


async def test_0x_call_ignores_client_owned_kwargs(server):
    vspc = await connect(server)
    fn = vspc.api("companies").get_companies
    page = await vspc.call(fn, limit=2, x_client_version="3.7", x_request_id="r1")
    assert isinstance(page, models.GetCompaniesResponse200)
    assert [c.name for c in page.data] == ["company 0", "company 1"]
