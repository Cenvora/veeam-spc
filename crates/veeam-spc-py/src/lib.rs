//! `veeam_spc._core`: the Rust client exposed to Python. The friendly API
//! (attribute dispatch, context manager, exceptions) lives in `python/veeam_spc`.

use std::sync::Arc;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use pythonize::{depythonize, pythonize};
use serde_json::{Map, Value};
use veeam_spc_core::{self as core, Operation};

/// Serialize a response for `call_json`; bytes are built while attached to Python.
fn to_bytes(raw: &[u8]) -> PyResult<Py<PyAny>> {
    Python::attach(|py| Ok(pyo3::types::PyBytes::new(py, raw).into_any().unbind()))
}

/// Turn a core error into the matching `veeam_spc.errors` exception.
fn to_py(err: core::Error) -> PyErr {
    Python::attach(|py| {
        let build = || -> PyResult<PyErr> {
            let errors = py.import("veeam_spc.errors")?;
            let msg = err.to_string();
            let exc = match &err {
                core::Error::Api {
                    status,
                    code,
                    message,
                    body,
                } => {
                    let body = match body {
                        Some(v) => pythonize(py, v)?.unbind(),
                        None => py.None(),
                    };
                    errors.getattr("ApiError")?.call1((
                        msg,
                        *status,
                        code.clone(),
                        message.clone(),
                        body,
                    ))?
                }
                core::Error::Auth { status, .. } => {
                    errors.getattr("AuthError")?.call1((msg, *status))?
                }
                core::Error::Session { .. } => errors.getattr("SessionError")?.call1((msg, 401))?,
                core::Error::NotInVersion { .. } => {
                    errors.getattr("NotInVersionError")?.call1((msg,))?
                }
                core::Error::Unsupported(_) => errors.getattr("UnsupportedError")?.call1((msg,))?,
                core::Error::UnknownOperation(_)
                | core::Error::UnknownParam { .. }
                | core::Error::MissingArgument { .. }
                | core::Error::Config(_) => errors.getattr("ArgumentError")?.call1((msg,))?,
                core::Error::Transport(_)
                | core::Error::TooLarge(_)
                | core::Error::VersionDetection(_) => {
                    errors.getattr("TransportError")?.call1((msg,))?
                }
                _ => errors.getattr("VeeamError")?.call1((msg,))?,
            };
            Ok(PyErr::from_value(exc))
        };
        build().unwrap_or_else(|e| e)
    })
}

fn to_object(value: Value) -> PyResult<Py<PyAny>> {
    Python::attach(|py| Ok(pythonize(py, &value)?.unbind()))
}

fn params_map(params: Option<&Bound<'_, PyDict>>) -> PyResult<Map<String, Value>> {
    match params {
        Some(d) => Ok(depythonize(d.as_any())?),
        None => Ok(Map::new()),
    }
}

/// One logged-in VSPC session. Construct with `await Client.connect(...)`.
#[pyclass(frozen, module = "veeam_spc._core")]
struct Client {
    inner: Arc<core::Client>,
}

#[pymethods]
impl Client {
    #[staticmethod]
    #[pyo3(signature = (base_url, username=None, password=None, *, api_key=None, api_version=None, verify_tls=true, ca_pem=None, timeout=30.0, follow_redirects=false, max_response_bytes=core::DEFAULT_MAX_RESPONSE_BYTES))]
    #[allow(clippy::too_many_arguments)]
    fn connect<'py>(
        py: Python<'py>,
        base_url: String,
        username: Option<String>,
        password: Option<String>,
        api_key: Option<String>,
        api_version: Option<String>,
        verify_tls: bool,
        ca_pem: Option<String>,
        timeout: f64,
        follow_redirects: bool,
        max_response_bytes: u64,
    ) -> PyResult<Bound<'py, PyAny>> {
        let config = core::Config {
            base_url,
            username: username.unwrap_or_default(),
            password: password.unwrap_or_default(),
            api_key,
            api_version,
            verify_tls,
            ca_pem,
            timeout_secs: timeout,
            follow_redirects,
            max_response_bytes,
        };
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let inner = core::Client::connect(config).await.map_err(to_py)?;
            Ok(Client {
                inner: Arc::new(inner),
            })
        })
    }

    #[getter]
    fn api_version(&self) -> String {
        self.inner.api_version().to_string()
    }

    /// `await client.call("GetCompany", {"companyUid": ...}, body=None)`
    #[pyo3(signature = (op, params=None, body=None))]
    fn call<'py>(
        &self,
        py: Python<'py>,
        op: String,
        params: Option<&Bound<'py, PyDict>>,
        body: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let params = params_map(params)?;
        let body: Option<Value> = body.map(|b| depythonize(b)).transpose()?;
        let inner = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let value = inner
                .call(&op, &params, body.as_ref())
                .await
                .map_err(to_py)?;
            to_object(value)
        })
    }

    /// Every item of every page of a paginated operation.
    #[pyo3(signature = (op, params=None))]
    fn call_all<'py>(
        &self,
        py: Python<'py>,
        op: String,
        params: Option<&Bound<'py, PyDict>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let params = params_map(params)?;
        let inner = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let items = inner.call_all(&op, &params).await.map_err(to_py)?;
            to_object(Value::Array(items))
        })
    }

    /// Like `call`, but the response is returned as JSON bytes (`b"null"` when empty),
    /// so the Python side can validate it straight into a model.
    #[pyo3(signature = (op, params=None, body=None))]
    fn call_json<'py>(
        &self,
        py: Python<'py>,
        op: String,
        params: Option<&Bound<'py, PyDict>>,
        body: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let params = params_map(params)?;
        let body: Option<Value> = body.map(|b| depythonize(b)).transpose()?;
        let inner = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let raw = inner
                .call_raw(&op, &params, body.as_ref())
                .await
                .map_err(to_py)?;
            to_bytes(&raw)
        })
    }

    /// Like `call_all`, but the concatenated items come back as one JSON array in bytes.
    #[pyo3(signature = (op, params=None))]
    fn call_all_json<'py>(
        &self,
        py: Python<'py>,
        op: String,
        params: Option<&Bound<'py, PyDict>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let params = params_map(params)?;
        let inner = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let raw = inner.call_all_raw(&op, &params).await.map_err(to_py)?;
            to_bytes(&raw)
        })
    }

    fn logout<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let inner = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            inner.logout().await.map_err(to_py)
        })
    }

    fn __repr__(&self) -> String {
        format!(
            "<veeam_spc Client api_version={}>",
            self.inner.api_version()
        )
    }
}

/// API versions this build was generated from, oldest first.
#[pyfunction]
fn known_versions() -> Vec<String> {
    core::KNOWN_VERSIONS
        .iter()
        .map(ToString::to_string)
        .collect()
}

/// Whether `api_version` has `operation` and, if given, its `parameter`
/// (`"body"` for the request body). See `core::supports`.
#[pyfunction]
#[pyo3(signature = (api_version, operation, parameter=None))]
fn supports(api_version: &str, operation: &str, parameter: Option<&str>) -> bool {
    core::supports(api_version, operation, parameter)
}

/// The operation table, for dynamic dispatch: one dict per operation.
#[pyfunction]
fn operations(py: Python<'_>) -> PyResult<Bound<'_, PyList>> {
    let list = PyList::empty(py);
    for op in Operation::all() {
        let d = PyDict::new(py);
        d.set_item("id", op.id)?;
        d.set_item("snake", op.snake)?;
        d.set_item("method", op.method)?;
        d.set_item("path", op.path)?;
        // Kept for callers that read the range themselves; supports() is the check to use.
        d.set_item("since", op.since.to_string())?;
        d.set_item("until", op.until.to_string())?;
        d.set_item("paginated", op.is_paginated())?;
        // The order the generated stub takes positional arguments in.
        let mut positional: Vec<&str> = op
            .params
            .iter()
            .filter(|p| p.required)
            .map(|p| p.snake)
            .collect();
        if op.body_required {
            positional.push("body");
        }
        d.set_item("positional", positional)?;
        let names: Vec<&str> = op.params.iter().map(|p| p.snake).collect();
        d.set_item("params", names)?;
        d.set_item("body", !matches!(op.body, core::BodyKind::None))?;
        list.append(d)?;
    }
    Ok(list)
}

fn probe_options(verify_tls: bool, ca_pem: Option<String>, timeout: f64) -> core::ProbeOptions {
    core::ProbeOptions {
        verify_tls,
        ca_pem,
        timeout_secs: timeout,
    }
}

/// `await detect_rest_api(host)`: the first port in
/// `ports` that serves the REST API, or `None`.
#[pyfunction]
#[pyo3(signature = (host, *, ports=None, verify_tls=true, ca_pem=None, timeout=8.0))]
fn detect_rest_api(
    py: Python<'_>,
    host: String,
    ports: Option<Vec<u16>>,
    verify_tls: bool,
    ca_pem: Option<String>,
    timeout: f64,
) -> PyResult<Bound<'_, PyAny>> {
    let opts = probe_options(verify_tls, ca_pem, timeout);
    let ports = ports.unwrap_or_default();
    pyo3_async_runtimes::tokio::future_into_py(py, async move {
        let found = core::detect_rest_api(&host, &ports, &opts)
            .await
            .map_err(to_py)?;
        Ok(found.map(|ep| ep.port))
    })
}

#[pymodule]
fn _core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Client>()?;
    m.add_function(wrap_pyfunction!(known_versions, m)?)?;
    m.add_function(wrap_pyfunction!(operations, m)?)?;
    m.add_function(wrap_pyfunction!(supports, m)?)?;
    m.add_function(wrap_pyfunction!(detect_rest_api, m)?)?;
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    Ok(())
}
