<h1 align="center">
<br>
<img src="https://raw.githubusercontent.com/Cenvora/veeam-spc/main/media/Veeam_logo_2024_RGB_main_20.png"
     alt="Veeam Logo"
     height="100">
<br>
<br>
Veeam Service Provider Console API Client
</h1>

<h4 align="center">
One Rust core with Python and Go wrappers for the Veeam Service Provider Console REST API
</h4>

<!-- Summary -->
This project is an independent, open source client for the Veeam Service Provider Console (VSPC) <a href="https://helpcenter.veeam.com/docs/vac/rest/reference/vspc-rest.html">REST API</a>. It is not affiliated with, endorsed by, or sponsored by Veeam Software.
<!-- Summary -->

> **1.0.** This repository replaces [veeam-spc-python](https://github.com/Cenvora/veeam-spc-python) and the separate Go SDK. The PyPI package keeps the name `veeam-spc`; pin `veeam-spc<1` to stay on the 0.x code. [DESIGN.md](DESIGN.md) explains why, and what changes in 1.0.

## Why one core

The HTTP client, login, token refresh, version negotiation and pagination are written once, in Rust. Each language wrapper is a thin layer over that core, so a new Veeam release means one change in one repository instead of one per language.

| | veeam-spc 0.5 (Python) | veeam-spc 1.0 |
| --- | --- | --- |
| Installed, with dependencies | 77.9 MB, 15,925 files | 4.5 MB, 16 files |
| Start to first result | 1,310 ms | 248 ms |
| Peak memory | 100.1 MB | 42.4 MB |
| Concurrent calls/s | 368 | 1,991 |
| API versions | one generated package per version | one operation table for all versions |
| Languages | Python | Python, Go, Rust |

| Language | Package | How it reaches the core |
| --- | --- | --- |
| Python ≥3.10 | `veeam-spc` on PyPI (abi3 wheel) | PyO3 extension module |
| Go ≥1.25 | `github.com/Cenvora/veeam-spc/go/vspc` | C ABI library loaded with purego (no cgo) |
| Rust | `veeam-spc-core` crate | native |

[benchmarks/](benchmarks/README.md) compares 0.5.0 and 1.0 on startup, memory, latency and CPU.

## Supported Versions

<table>
  <tr><th>VSPC Version</th><th>API Version</th><th>Supported</th></tr>
  <tr><td>9.4</td><td>3.8</td><td>&#9989;</td></tr>
  <tr><td>9.3</td><td>3.7</td><td>&#9989;</td></tr>
  <tr><td>9.2</td><td>3.6.2</td><td>&#9989;</td></tr>
  <tr><td>9.1</td><td>3.6.1</td><td>&#9989;</td></tr>
  <tr><td>9.0</td><td>3.6</td><td>&#9989;</td></tr>
  <tr><td>8.1</td><td>3.5.1</td><td>&#9989;</td></tr>
  <tr><td>&lt; 8.1</td><td>&lt; 3.5.1</td><td>&#10060;</td></tr>
</table>

All 1,077 operations across these versions are available in every language. Each operation and query parameter records which API versions have it. If the connected server's version can't serve a call, the client refuses it with a clear error instead of sending it and getting an error back.

## How to support new API versions

No local tooling is needed:

1. Download the new version's OpenAPI 3 JSON from the [VSPC REST API reference](https://helpcenter.veeam.com/docs/vac/rest/reference/vspc-rest.html).
2. On GitHub, open the `specs/` folder and choose **Add file → Upload files**. Upload the spec as `vspc_rest_X_Y[_Z].oas3.json` (for example `vspc_rest_3_8.oas3.json`), add the console release that serves it to `specs/versions.json`, then pick **Create a new branch and start a pull request**.
3. The *Regenerate* workflow runs the code generator and commits the regenerated Rust, Python and Go files to your pull request. CI then builds and tests all three languages.
4. Add the release to the table above, merge, and publish a GitHub release. The release workflow builds the wheels and native libraries and publishes them to PyPI.

To do it locally instead, put the spec in `specs/`, run `python codegen/gen.py` (standard library only), and commit the result.

## Install

### From PyPI
```sh
pip install veeam-spc
```

### Go
```sh
go get github.com/Cenvora/veeam-spc/go/vspc@latest
```
Download the native library for your platform from the [releases page](https://github.com/Cenvora/veeam-spc/releases). The Go package looks for it in `$VEEAM_SPC_LIB`, then next to the executable, then on the system library path. The file is `veeam_spc.dll`, `libveeam_spc.so` or `libveeam_spc.dylib`, depending on the platform.

### From Source
```sh
git clone https://github.com/Cenvora/veeam-spc.git
cd veeam-spc
pip install maturin
maturin develop            # builds the Rust core and installs the Python package
```

## Usage

### Python

#### Create a client and connect
```python
import asyncio
from veeam_spc import VeeamClient


async def main():
    vspc = await VeeamClient.connect(
        "https://vspc.example.com:1280",
        "administrator",
        "SuperSecretPassword",
        verify_tls=False,  # VSPC ships a self-signed certificate
    )
    print(vspc.api_version)  # from the server's release, e.g. "3.8"

    # use the client...

    await vspc.logout()


asyncio.run(main())
```

`VeeamClient` is also an async context manager that logs out on exit:

```python
async with await VeeamClient.connect(base_url, username, password) as vspc:
    ...
```

If you leave `api_version` unset, the client reads the console release from `GET /api/v3/about` after logging in and uses the API version that release serves (a console newer than this library gets the newest version it knows). Pass `api_version="3.6.2"` to pin one. Every request sends it in the `X-Client-Version` header. Instead of `verify_tls=False`, you can trust the server's own certificate with `ca_pem="-----BEGIN CERTIFICATE-----..."`.

To log in with an API key instead of a password, pass `api_key="..."` and leave out the username and password. The key is sent as a bearer token and never refreshed.

#### Timeouts
Every request times out after 30 seconds by default. Pass `timeout=` in seconds to change it.

#### Find the REST API port

`detect_rest_api` probes `GET /api/v3/about` on each port without credentials: a VSPC server answers with data or asks for a login (401 or 403). VSPC serves the REST API on 1280 by default; pass `ports=` if yours was changed:

```python
from veeam_spc import detect_rest_api

endpoint = await detect_rest_api("vspc.example.com", verify_tls=False)
if endpoint:
    print(endpoint.port)  # e.g. 1280
    base_url = f"https://vspc.example.com{endpoint.base_url_suffix}"
```

To check before calling whether a version has an operation, or one of its parameters, use `supports`. It reads the specs compiled into the SDK and makes no request:

```python
from veeam_spc import supports

supports("3.6.2", "get_active_ui_proxy_sessions")  # False: arrived in 3.7
supports("3.7", "get_companies", "limit")  # True
```

#### Call an API endpoint
Every operation is a method named after its operation ID in snake_case. Path parameters can be positional, and everything else is a keyword argument. Results are plain JSON, exactly as the server sends them: VSPC wraps every answer as `{"data": ..., "meta": {"pagingInfo": ...}, "errors": [...]}`.

```python
about = await vspc.get_about_information()
company = await vspc.get_company("c0ffee00-0000-0000-0000-000000000000")
page = await vspc.get_companies(limit=100, filter_='[{"property":"name","operation":"contains","value":"Contoso"}]')
created = await vspc.create_company(body={...})
```

Generated stubs type every method, argument and result. Responses and request bodies are `TypedDict`s from `veeam_spc.models`, and enums are string `Literal`s. A type checker such as [ty](https://github.com/astral-sh/ty) or pyright then catches a misspelt key, a wrong enum value or a bad body before the call is made. At runtime they are still plain dicts, so the typing costs nothing:

```python
from veeam_spc import models

companies: list[models.Company] = await vspc.get_companies_all()
status = companies[0]["status"]  # "Active", "Disabled", "Expired", ...
```

Keys keep the server's camelCase (`company["instanceUid"]`), and dates, UUIDs and enums stay strings, exactly as they arrive. A parameter named after a Python keyword gets a trailing underscore (`filter_=`). You can also call any operation by name: `await vspc.call("GetCompanies", {"limit": 50})`.

#### Pagination
List operations take `offset` and `limit` (up to 500) and return one page, with the total in `meta.pagingInfo`. Every paginated operation has an `_all` twin that follows the pages for you and returns the combined `data`:

```python
page = await vspc.get_companies(limit=50, offset=0)
companies = await vspc.get_companies_all()
```

#### Errors
The client handles authentication for you:

- An expired token is refreshed once, even when several calls need it at the same time.
- If the server refuses the refresh, the client falls back to the password login.
- A call that hits a revoked session is retried once after a fresh login.
- VSPC has no endpoint to revoke a token, so `logout()` only forgets it locally.

| Exception | Meaning | What to do |
| --- | --- | --- |
| `veeam_spc.AuthError` | The server refused the username or password. | Ask for new credentials. |
| `veeam_spc.SessionError` | The server rejected the session even after a fresh login. | Retry later; it isn't a credentials problem. |
| `veeam_spc.ApiError` | The server returned an error. `.status` holds the HTTP status, `.code` the first entry's `code` from the `errors` array, `.message` the joined messages, and `.body` the parsed JSON body, if any. | Depends on the call. |
| `veeam_spc.NotInVersionError` | The operation or parameter needs a different API version than the server has. | Upgrade VSPC or skip the feature. |
| `veeam_spc.TransportError` | The server couldn't be reached, or the request timed out. | Treat as transient. |

All of them subclass `veeam_spc.VeeamError`. `AuthError` and `SessionError` also subclass `PermissionError`, so code that catches `PermissionError` keeps working.

### Go

```go
c, err := vspc.Connect(ctx, vspc.Config{
    BaseURL:            "https://vspc.example.com:1280",
    Username:           "administrator",
    Password:           "SuperSecretPassword",
    InsecureSkipVerify: true, // VSPC ships a self-signed certificate
})
if err != nil {
    return err
}
defer c.Logout(ctx)

var company struct {
    Data struct{ InstanceUID string `json:"instanceUid"`; Name string }
}
err = c.CallInto(ctx, vspc.OpGetCompany, vspc.Params{"companyUid": uid}, nil, &company)

companies, err := c.CallAll(ctx, vspc.OpGetCompanies, nil)

// Find the REST API port without credentials (nil ports means 1280).
endpoint, err := vspc.DetectRESTAPI(ctx, "vspc.example.com", nil, vspc.ProbeOptions{InsecureSkipVerify: true})
```

To log in with an API key, set `APIKey` instead of a username and password.

Errors are `*vspc.Error` values. Each has a `Kind`: `api`, `auth`, `session`, `not_in_version`, `unsupported`, `transport` or `argument`. API errors also carry `Status` and `Code`.

## Development

```sh
cargo test --workspace                       # Rust core, with a mock VSPC server
cargo build --release -p veeam-spc-ffi
maturin develop && pytest python/tests       # Python
ruff format --check . && ruff check . && ty check   # Python lint and types
cd go/vspc && VEEAM_SPC_LIB=../../target/release/libveeam_spc.so go test ./...   # Go
```

## Contributing
1. Fork the repository
2. Create a feature branch
3. Make your changes, with tests
4. Submit a pull request

## 🤝 Core Contributors
This project is made possible thanks to the efforts of:

- [Jonah May](https://github.com/JonahMMay)
- [Maurice Kevenaar](https://github.com/mkevenaar)

We’re grateful for their continued support and contributions.

## License

Apache-2.0
