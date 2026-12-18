# Design

## Why one Rust core

The old SDKs were generated separately for each language and API version.

- `veeam-spc` 0.5.0, installed with its dependencies, is 77.9 MB and 15,925 files: a full generated client for each API version.
- Every Veeam release meant regenerating, fixing and releasing each repo.

Here, auth, version negotiation, pagination, error mapping and the operation table live once in Rust. The wrappers only translate types.

| | Old Python package | 1.0 |
|---|---|---|
| Native code | none (all generated Python) | one extension module, 1.8 MB wheel |
| Installed files, with dependencies | 15,925 | 16 |
| Go side | none | one shared library and a thin purego wrapper |

## Layout

```
specs/                      vspc_rest_<X_Y[_Z]>.oas3.json per API version (3.5.1 to 3.7), versions.json maps API to console release
codegen/gen.py              merges the specs and writes the three generated files (stdlib only)
crates/veeam-spc-core        Rust client: Config, Client::{connect, call, call_all, logout}
  src/generated.rs          operation table (method, path, params, first/last API version, older paths)
crates/veeam-spc-py          PyO3 module veeam_spc._core (abi3-py310, async through pyo3-async-runtimes)
crates/veeam-spc-ffi         cdylib "veeam_spc": a C ABI that passes JSON envelopes, used by Go
python/veeam_spc             VeeamClient (dynamic snake_case methods), _api.pyi and models.pyi (generated types)
go/vspc                      Client over purego; operations.go (generated Op* constants)
```

## Key decisions

- **One merged operation table, not one client per version.** Each operation records the API versions that have it, and each query parameter records the version that added it. When a call names an operation or parameter the connected server doesn't support, it fails with `NotInVersion` before any request is sent.
- **Generic JSON calls instead of generated models.** A call is `call(operation, params, body)` and returns the server's JSON. This is what keeps the package small and a new VSPC release to one spec file. Types come from generated stubs (Python: `_api.pyi` plus `models.pyi`, a `TypedDict` for every schema, merged across all spec versions) and constants (Go). The TypedDicts exist only for type checkers; `models.py` maps each name to `dict` or `str` at runtime, so importing them costs nothing.
- **Version negotiation.** Every VSPC release serves one REST API version under `/api/v3`, chosen per request by the `X-Client-Version` header. If `api_version` isn't set, the client logs in, reads `data.serverVersion` from `GET /api/v3/about` and maps the console release to its API version through `specs/versions.json` (a release newer than any known gets the newest version).
- **Renamed and dropped parameters.** A parameter can have a different name per version (`StartBackupFailoverPlan` takes `date-time` in 3.5.1 and `dateTime` from 3.6); the caller passes the snake_case name and the client sends the spelling the connected version uses. Parameters that a later version dropped stay optional in the stubs.
- **Auth.** `POST /api/v3/token` with a form body (password grant, then refresh grant), or a static API key sent as the bearer token. VSPC has no revoke endpoint, so `logout` only forgets the token locally.
- **Errors.** Five categories, identical in all three languages:
  - `Api` (with status, and the problem's `errorCode` or `title`)
  - `Auth`
  - `NotInVersion`
  - `Unsupported`
  - `Transport`

  Argument errors come from the wrappers.
- **TLS.** rustls on the ring backend; a custom CA can be passed as PEM. `verify_tls=false` exists for lab servers.
- **Go without cgo.** purego loads the library at runtime, so `go build` needs no C toolchain and cross-compiles normally.

## Limits of the prototype

- Binary and multipart operations (file downloads and uploads) return `Unsupported`.
- A Go `context` is checked before a call but does not cancel a request already in flight.
- Go users need the native library, which each GitHub release attaches per platform. A `go:embed` of every platform's library (zero setup, a bigger module) is still an option for later.
- Token refresh is implemented but only exercised by the mock tests, not by a real VSPC server yet.

## Migration (breaking: 1.0)

- Responses are dicts and lists, not attrs model objects. Code like `company.name` becomes `company["name"]`. The stubs type them as `TypedDict`s (`veeam_spc.models`), so a type checker still knows every key; dates, UUIDs and enums stay strings.
- Errors are raised (`ApiError`, `AuthError`, ...) instead of being returned as an error model, and there is no `UNSET`: a missing optional key is simply absent.
- Method names follow the spec's operationId in snake_case. The old generated `get_companies.asyncio(client=..., limit=50)` style becomes `await vspc.get_companies(limit=50)`.
- Building a client per API version becomes `await VeeamClient.connect(base_url, username, password)`, which negotiates the version when none is given.
- The Home Assistant integrations must pin `veeam-spc>=1.0,<2` and update their coordinator code in the same release.

## Repositories

The plan is to reuse the original names for the unified SDKs (`Cenvora/veeam-br` first, then `Cenvora/veeam-365` and `Cenvora/veeam-spc`, with SPC and AZ built the same way). The existing language-specific repos keep their `-python` and `-go` names and are archived once 1.0 ships. The PyPI package keeps the name `veeam-spc`.
