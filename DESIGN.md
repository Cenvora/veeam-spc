# Design

## Why one Rust core

The old SDKs were generated separately for each language and API version.

- `veeam-spc` 0.5.0, installed with its dependencies, is 77.9 MB and 15,925 files: a full generated client for each API version.
- Every Veeam release meant regenerating, fixing and releasing each repo.

Here, auth, version negotiation, pagination, error mapping and the operation table live once in Rust. The wrappers only translate types.

| | Old Python package | 1.1 |
|---|---|---|
| Native code | none (all generated Python) | one extension module plus generated Pydantic models |
| Installed files, with dependencies | 15,925 | far fewer (Pydantic included; see benchmarks/README.md) |
| Go side | none | one shared library and a thin purego wrapper |

## Layout

```
specs/                      vspc_rest_<X_Y[_Z]>.oas3.json per API version (3.5.1 to 3.8), versions.json maps API to console release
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
- **Generic calls, generated models.** The core makes every call as `call(operation, params, body)` and returns the server's JSON, so a new VSPC release is still one spec file. The wrappers parse that JSON into generated types: Pydantic v2 models in Python (`veeam_spc.models`, with the 0.x class, field and enum names, merged across all spec versions, including the `{data, meta, errors}` response envelopes such as `GetCompaniesResponse200`) and structs in Go (`go/vspc/models`). Both are lenient: unknown fields are kept, unknown enum values are accepted, and a value that contradicts the spec is dropped with a warning instead of failing the call. `call_raw` and `call_all_raw` return the JSON unparsed.
- **Version negotiation.** Every VSPC release serves one REST API version under `/api/v3`, chosen per request by the `X-Client-Version` header. If `api_version` isn't set, the client logs in, reads `data.serverVersion` from `GET /api/v3/about` and maps the console release to its API version through `specs/versions.json` (a release newer than any known gets the newest version).
- **Renamed and dropped parameters.** A parameter can have a different name per version (`StartBackupFailoverPlan` takes `date-time` in 3.5.1 and `dateTime` from 3.6); the caller passes the snake_case name and the client sends the spelling the connected version uses. Parameters that a later version dropped stay optional in the stubs.
- **Auth.** `POST /api/v3/token` with a form body (password grant, then refresh grant), or a static API key sent as the bearer token (`token=` in Python, `APIKey` in Go). VSPC has no revoke endpoint, so `logout` only forgets the token locally.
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

## Migration from 0.x (1.1)

1.1 keeps the 0.x API wherever it can, so most 0.x code runs unchanged:

- Results are models again: `result.data[0].name`, `models.Company`, `models.GetCompaniesResponse200`. Fields are snake_case, and dates, UUIDs and enums are parsed as in 0.x. Each response is the VSPC envelope model, so the payload is under `.data` and paging under `.meta.paging_info`; the `*_all` methods return the flattened list of items.
- The 0.x import paths still work: `veeam_spc.v3_7.models`, `veeam_spc.v3_7.api.companies` (call `get_companies.asyncio` through `vspc.call(...)`), `veeam_spc.v3_7.errors.UnexpectedStatus` (now `ApiError`), and `veeam_spc.v3_7.types.UNSET`, which is now `None`. `veeam_spc.v3_8` (VSPC 9.4) is new.
- `VeeamClient(host, api_version, verify_ssl, username=..., password=..., token=...)` and `await client.connect()` work as before; `token` is the VSPC API key. Leaving `api_version` unset now detects it from the server.
- `veeam_spc.discovery` keeps `newest_first`, `oldest_first`, `api_version_for_server`, `detect_server_version` and `detect_api_version`; the detect functions take a 1.1 `VeeamClient`.
- Errors are raised (`ApiError`, `AuthError`, ...) instead of being returned as an error model. `VeeamAuthenticationError` is an alias for `AuthError`.
- Every operation is also a method in snake_case (`await vspc.get_companies(limit=50)`), which is the recommended style for new code.

The language-specific repos keep their `-python` and `-go` names and are archived. The PyPI package keeps the name `veeam-spc`.
