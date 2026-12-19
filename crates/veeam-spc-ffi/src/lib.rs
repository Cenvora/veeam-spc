//! C ABI over `veeam-spc-core`, for languages that load a shared library at
//! runtime (the Go binding uses purego, so no C compiler is needed).
//!
//! Every function that can fail returns a NUL-terminated UTF-8 JSON string the
//! caller must release with [`vspc_free`]:
//!
//! * success: `{"ok": <value>}`
//! * failure: `{"error": {"kind": "...", "message": "...", "status": 404, "code": "NotFound"}}`
//!
//! Calls block the calling thread on a shared multi-threaded Tokio runtime, so
//! they are safe to make from many threads (goroutines) at once.

use std::collections::HashMap;
use std::ffi::{CStr, CString, c_char};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};

use serde_json::{Map, Value, json};
use tokio::runtime::Runtime;
use veeam_spc_core::{Client, Config, Error, ProbeOptions};

fn runtime() -> &'static Runtime {
    static RT: OnceLock<Runtime> = OnceLock::new();
    RT.get_or_init(|| {
        tokio::runtime::Builder::new_multi_thread()
            .enable_all()
            .thread_name("veeam-spc")
            .build()
            .expect("start the Tokio runtime")
    })
}

fn clients() -> &'static Mutex<HashMap<u64, Arc<Client>>> {
    static CLIENTS: OnceLock<Mutex<HashMap<u64, Arc<Client>>>> = OnceLock::new();
    CLIENTS.get_or_init(Default::default)
}

static NEXT_HANDLE: AtomicU64 = AtomicU64::new(1);

type Outcome = Result<Value, Value>;

fn error_json(err: &Error) -> Value {
    let kind = match err {
        Error::Api { .. } => "api",
        Error::Auth { .. } => "auth",
        Error::Session { .. } => "session",
        Error::NotInVersion { .. } => "not_in_version",
        Error::Unsupported(_) => "unsupported",
        Error::Config(_)
        | Error::UnknownOperation(_)
        | Error::UnknownParam { .. }
        | Error::MissingArgument { .. } => "argument",
        Error::Transport(_) | Error::TooLarge(_) | Error::VersionDetection(_) => "transport",
        _ => "other",
    };
    let mut e = json!({ "kind": kind, "message": err.to_string() });
    if let Some(status) = err.status() {
        e["status"] = json!(status);
    }
    match err {
        Error::Api { code, .. } => e["code"] = json!(code),
        // reqwest's message does not say a request timed out; callers branch on this code instead.
        Error::Transport(t) if t.is_timeout() => e["code"] = json!("timeout"),
        Error::VersionDetection(_) => e["code"] = json!("version_detection"),
        _ => {}
    }
    e
}

fn argument_error(message: String) -> Value {
    json!({ "kind": "argument", "message": message })
}

/// Like [`respond`], for a body the core has already checked is JSON: it is spliced
/// into `{"ok": ...}` as is, not parsed and re-encoded.
fn respond_raw(f: impl FnOnce() -> Result<Vec<u8>, Value>) -> *mut c_char {
    match catch_unwind(AssertUnwindSafe(f)) {
        Ok(Ok(raw)) => {
            let mut out = Vec::with_capacity(raw.len() + 7);
            out.extend_from_slice(b"{\"ok\":");
            out.extend_from_slice(&raw);
            out.push(b'}');
            // Valid JSON has no raw NUL byte, so this only fails on a broken core.
            CString::new(out).map_or(std::ptr::null_mut(), CString::into_raw)
        }
        Ok(Err(e)) => respond(|| Err(e)),
        Err(_) => respond(|| Err(json!({ "kind": "other", "message": "panic inside veeam-spc" }))),
    }
}

/// Runs `f`, turning its outcome (or a panic) into an owned JSON C string.
fn respond(f: impl FnOnce() -> Outcome) -> *mut c_char {
    let envelope = match catch_unwind(AssertUnwindSafe(f)) {
        Ok(Ok(v)) => json!({ "ok": v }),
        Ok(Err(e)) => json!({ "error": e }),
        Err(_) => json!({ "error": { "kind": "other", "message": "panic inside veeam-spc" } }),
    };
    // serde_json never emits a NUL byte inside a string, so this cannot fail.
    CString::new(envelope.to_string()).map_or(std::ptr::null_mut(), CString::into_raw)
}

/// Borrows a C string argument. Null is `None`.
///
/// # Safety
/// `ptr` must be null or a valid NUL-terminated string for the call's duration.
unsafe fn arg<'a>(ptr: *const c_char, name: &str) -> Result<Option<&'a str>, Value> {
    if ptr.is_null() {
        return Ok(None);
    }
    // SAFETY: guaranteed by the caller.
    unsafe { CStr::from_ptr(ptr) }
        .to_str()
        .map(Some)
        .map_err(|_| argument_error(format!("{name} is not valid UTF-8")))
}

fn parse_json(text: Option<&str>, name: &str) -> Result<Option<Value>, Value> {
    match text {
        None | Some("") => Ok(None),
        Some(t) => serde_json::from_str(t)
            .map(Some)
            .map_err(|e| argument_error(format!("{name} is not valid JSON: {e}"))),
    }
}

fn parse_params(text: Option<&str>) -> Result<Map<String, Value>, Value> {
    match parse_json(text, "params")? {
        None | Some(Value::Null) => Ok(Map::new()),
        Some(Value::Object(m)) => Ok(m),
        Some(_) => Err(argument_error("params must be a JSON object".into())),
    }
}

fn client(handle: u64) -> Result<Arc<Client>, Value> {
    clients()
        .lock()
        .unwrap_or_else(|p| p.into_inner())
        .get(&handle)
        .cloned()
        .ok_or_else(|| argument_error(format!("unknown or closed client handle {handle}")))
}

/// Releases a string returned by any other `vspc_` function. Null is ignored.
///
/// # Safety
/// `s` must come from this library and not have been freed already.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn vspc_free(s: *mut c_char) {
    if !s.is_null() {
        // SAFETY: produced by CString::into_raw in `respond`.
        drop(unsafe { CString::from_raw(s) });
    }
}

/// `{"ok": {"version": "...", "api_versions": [...]}}`
#[unsafe(no_mangle)]
pub extern "C" fn vspc_info() -> *mut c_char {
    respond(|| {
        Ok(json!({
            "version": env!("CARGO_PKG_VERSION"),
            "api_versions": veeam_spc_core::KNOWN_VERSIONS.iter().map(ToString::to_string).collect::<Vec<_>>(),
        }))
    })
}

/// `{"ok": true|false}`: whether `api_version` has `operation` and, when
/// `parameter` is neither null nor empty, that parameter (`"body"` for the
/// request body). See `veeam_spc_core::supports`.
///
/// # Safety
/// Each argument must be null or a valid NUL-terminated string.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn vspc_supports(
    api_version: *const c_char,
    operation: *const c_char,
    parameter: *const c_char,
) -> *mut c_char {
    respond(|| {
        // SAFETY: forwarded from the caller.
        let (version, op, param) = unsafe {
            (
                arg(api_version, "api_version")?,
                arg(operation, "operation")?,
                arg(parameter, "parameter")?,
            )
        };
        Ok(json!(veeam_spc_core::supports(
            version.unwrap_or(""),
            op.unwrap_or(""),
            param.filter(|s| !s.is_empty()),
        )))
    })
}

/// Logs in. `config_json` holds the core `Config` fields (`base_url`,
/// `username` and `password` or `api_key`, optional `api_version`, `verify_tls`, `ca_pem`,
/// `timeout_secs`). Returns `{"ok": {"handle": N, "api_version": "..."}}`.
///
/// # Safety
/// `config_json` must be a valid NUL-terminated string.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn vspc_connect(config_json: *const c_char) -> *mut c_char {
    respond(|| {
        // SAFETY: forwarded from the caller.
        let text = unsafe { arg(config_json, "config") }?;
        let config: Config = serde_json::from_str(text.unwrap_or(""))
            .map_err(|e| argument_error(format!("invalid config: {e}")))?;
        let client = runtime()
            .block_on(Client::connect(config))
            .map_err(|e| error_json(&e))?;
        let api_version = client.api_version().to_string();
        let handle = NEXT_HANDLE.fetch_add(1, Ordering::Relaxed);
        clients()
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .insert(handle, Arc::new(client));
        Ok(json!({ "handle": handle, "api_version": api_version }))
    })
}

/// Calls one operation. `params_json` is an object (or null), `body_json` any
/// JSON value (or null for no body). Returns `{"ok": <response body>}`.
///
/// # Safety
/// Each pointer must be null or a valid NUL-terminated string.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn vspc_call(
    handle: u64,
    op: *const c_char,
    params_json: *const c_char,
    body_json: *const c_char,
) -> *mut c_char {
    respond_raw(|| {
        // SAFETY: forwarded from the caller.
        let (op, params, body) = unsafe {
            (
                arg(op, "op")?.unwrap_or(""),
                parse_params(arg(params_json, "params")?)?,
                parse_json(arg(body_json, "body")?, "body")?,
            )
        };
        let client = client(handle)?;
        runtime()
            .block_on(client.call_raw(op, &params, body.as_ref()))
            .map_err(|e| error_json(&e))
    })
}

/// Fetches every page of a paginated operation. Returns `{"ok": [items...]}`.
///
/// # Safety
/// Each pointer must be null or a valid NUL-terminated string.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn vspc_call_all(
    handle: u64,
    op: *const c_char,
    params_json: *const c_char,
) -> *mut c_char {
    respond_raw(|| {
        // SAFETY: forwarded from the caller.
        let (op, params) = unsafe {
            (
                arg(op, "op")?.unwrap_or(""),
                parse_params(arg(params_json, "params")?)?,
            )
        };
        let client = client(handle)?;
        runtime()
            .block_on(client.call_all_raw(op, &params))
            .map_err(|e| error_json(&e))
    })
}

/// Logs out on the server and releases the handle (even if logout fails).
#[unsafe(no_mangle)]
pub extern "C" fn vspc_logout(handle: u64) -> *mut c_char {
    respond(|| {
        let client = client(handle)?;
        let result = runtime().block_on(client.logout());
        vspc_close(handle);
        result.map(|()| Value::Null).map_err(|e| error_json(&e))
    })
}

/// Releases a handle without contacting the server.
#[unsafe(no_mangle)]
pub extern "C" fn vspc_close(handle: u64) {
    clients()
        .lock()
        .unwrap_or_else(|p| p.into_inner())
        .remove(&handle);
}

fn parse_probe(text: Option<&str>) -> Result<ProbeOptions, Value> {
    match parse_json(text, "options")? {
        None | Some(Value::Null) => Ok(ProbeOptions::default()),
        Some(v) => serde_json::from_value(v)
            .map_err(|e| argument_error(format!("invalid probe options: {e}"))),
    }
}

/// Finds which port on `host` serves the REST API, preferring earlier ports in
/// `ports_json` (a JSON array; null or `[]` means 1280). Returns
/// `{"ok": {"port": 1280}}`, or `{"ok": null}`.
///
/// # Safety
/// Each pointer must be null or a valid NUL-terminated string.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn vspc_detect_rest_api(
    host: *const c_char,
    ports_json: *const c_char,
    opts_json: *const c_char,
) -> *mut c_char {
    respond(|| {
        // SAFETY: forwarded from the caller.
        let (host, ports, opts) = unsafe {
            (
                arg(host, "host")?.unwrap_or(""),
                parse_json(arg(ports_json, "ports")?, "ports")?,
                parse_probe(arg(opts_json, "options")?)?,
            )
        };
        let ports: Vec<u16> = match ports {
            None | Some(Value::Null) => Vec::new(),
            Some(v) => serde_json::from_value(v).map_err(|e| {
                argument_error(format!("ports must be an array of port numbers: {e}"))
            })?,
        };
        let found = runtime()
            .block_on(veeam_spc_core::detect_rest_api(host, &ports, &opts))
            .map_err(|e| error_json(&e))?;
        Ok(found.map_or(Value::Null, |ep| json!({ "port": ep.port })))
    })
}
