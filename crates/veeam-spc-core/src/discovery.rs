//! Find the port a VSPC server's REST API answers on, without logging in.
//!
//! Every VSPC release serves its REST API under `/api/v3`; which API revision it speaks
//! comes from `GET /api/v3/about`, and that needs a token, so [`crate::Client`] reads it
//! after logging in. Anonymously the same request answers 401 (or 403), which is enough
//! to tell VSPC's REST API from anything else listening on a port. Detection is
//! best-effort: a host that answers nothing gives `Ok(None)`.

use std::net::Ipv6Addr;
use std::time::Duration;

use futures::future::join_all;
use serde::Deserialize;
use url::Url;

use crate::{Error, Result};

/// Path prefix of every REST operation, on every VSPC release.
pub(crate) const API_PREFIX: &str = "/api/v3";

/// Ports the REST API answers on, most current first: VSPC's default REST port.
pub const DEFAULT_PORTS: [u16; 1] = [1280];

/// TLS and timeout settings for the probes.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ProbeOptions {
    /// Verify the server's TLS certificate (VSPC ships a self-signed one).
    #[serde(default = "yes")]
    pub verify_tls: bool,
    /// Extra PEM CA certificate(s) to trust, e.g. the VSPC server's own.
    #[serde(default)]
    pub ca_pem: Option<String>,
    /// Per-probe timeout. Probes run concurrently, so this bounds the whole detection.
    #[serde(default = "probe_timeout")]
    pub timeout_secs: f64,
}

impl Default for ProbeOptions {
    fn default() -> Self {
        Self {
            verify_tls: true,
            ca_pem: None,
            timeout_secs: probe_timeout(),
        }
    }
}

fn yes() -> bool {
    true
}
fn probe_timeout() -> f64 {
    8.0
}

/// Where a server's REST API answers.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RestApiEndpoint {
    pub port: u16,
}

/// Find the port. `ports` are tried in order of preference (the first that answers like
/// VSPC's REST API wins); an empty slice means [`DEFAULT_PORTS`]. `host` is a name or
/// address without scheme or port.
pub async fn detect_rest_api(
    host: &str,
    ports: &[u16],
    opts: &ProbeOptions,
) -> Result<Option<RestApiEndpoint>> {
    let host = host_for_url(host)?;
    let ports = if ports.is_empty() {
        &DEFAULT_PORTS[..]
    } else {
        ports
    };
    let http = build_http(
        opts.verify_tls,
        opts.ca_pem.as_deref(),
        opts.timeout_secs,
        false,
    )?;
    let bases = ports
        .iter()
        .map(|port| parse_base(&format!("https://{host}:{port}")).map(|base| (*port, base)))
        .collect::<Result<Vec<_>>>()?;
    Ok(pick_endpoint(&http, &bases).await)
}

/// The first of `bases` (in order) whose `/api/v3/about` exists.
async fn pick_endpoint(http: &reqwest::Client, bases: &[(u16, Url)]) -> Option<RestApiEndpoint> {
    let answers = join_all(bases.iter().map(|(_, base)| serves_api(http, base))).await;
    bases
        .iter()
        .zip(answers)
        .find_map(|((port, _), ok)| ok.then_some(RestApiEndpoint { port: *port }))
}

/// Whether `base` answers `GET /api/v3/about` with 2xx, 401 or 403.
async fn serves_api(http: &reqwest::Client, base: &Url) -> bool {
    let mut url = base.clone();
    url.set_path(&format!(
        "{}{API_PREFIX}/about",
        base.path().trim_end_matches('/')
    ));
    matches!(
        http.get(url).send().await,
        Ok(r) if r.status().is_success() || matches!(r.status().as_u16(), 401 | 403)
    )
}

pub(crate) fn parse_base(base_url: &str) -> Result<Url> {
    let base = Url::parse(base_url.trim_end_matches('/'))
        .map_err(|e| Error::Config(format!("base_url: {e}")))?;
    if !matches!(base.scheme(), "https" | "http") {
        return Err(Error::Config("base_url must be http(s)".into()));
    }
    Ok(base)
}

pub(crate) fn build_http(
    verify_tls: bool,
    ca_pem: Option<&str>,
    timeout_secs: f64,
    follow_redirects: bool,
) -> Result<reqwest::Client> {
    // ring keeps the build free of cmake/nasm (aws-lc) on every platform we ship.
    // Its provider lacks post-quantum key exchange, which VSPC servers do not offer.
    #[allow(deprecated)]
    let _ = rustls::crypto::ring::default_provider().install_default();
    let timeout = Duration::try_from_secs_f64(timeout_secs)
        .ok()
        .filter(|t| !t.is_zero())
        .ok_or_else(|| Error::Config(format!("timeout must be positive, got {timeout_secs}")))?;
    let mut builder = reqwest::Client::builder()
        .timeout(timeout)
        .user_agent(concat!("veeam-spc-core/", env!("CARGO_PKG_VERSION")))
        .redirect(if follow_redirects {
            reqwest::redirect::Policy::default()
        } else {
            reqwest::redirect::Policy::none()
        })
        .tls_danger_accept_invalid_certs(!verify_tls);
    if let Some(pem) = ca_pem {
        for cert in reqwest::Certificate::from_pem_bundle(pem.as_bytes())
            .map_err(|e| Error::Config(format!("ca_pem: {e}")))?
        {
            builder = builder.add_root_certificate(cert);
        }
    }
    builder
        .build()
        .map_err(|e| Error::Config(format!("http client: {e}")))
}

/// `host` as it goes between `https://` and `:port`: IPv6 addresses get brackets.
fn host_for_url(host: &str) -> Result<String> {
    let host = host.trim();
    let bare = host.trim_start_matches('[').trim_end_matches(']');
    if bare.parse::<Ipv6Addr>().is_ok() {
        return Ok(format!("[{bare}]"));
    }
    if host.is_empty()
        || host.contains(['/', ':', '@', '?', '#', '[', ']'])
        || host.contains(char::is_whitespace)
    {
        return Err(Error::Config(format!(
            "host must be a name or address without scheme or port, got {host:?}"
        )));
    }
    Ok(host.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use wiremock::matchers::{method, path};
    use wiremock::{Mock, MockServer, ResponseTemplate};

    async fn serving(api: bool) -> MockServer {
        let server = MockServer::start().await;
        if api {
            Mock::given(method("GET"))
                .and(path("/api/v3/about"))
                // Anonymous probes get 401 from a real server.
                .respond_with(ResponseTemplate::new(401))
                .mount(&server)
                .await;
        }
        server
    }

    #[tokio::test]
    async fn first_answering_port_wins() {
        let preferred = serving(true).await;
        let other = serving(true).await;
        let silent = serving(false).await;
        let http = build_http(false, None, 5.0, false).unwrap();
        let base = |s: &MockServer| Url::parse(&s.uri()).unwrap();
        let bases = [
            (1, base(&silent)),
            (1280, base(&preferred)),
            (4444, base(&other)),
        ];
        let found = pick_endpoint(&http, &bases).await.unwrap();
        assert_eq!(found.port, 1280);
        assert_eq!(pick_endpoint(&http, &bases[..1]).await, None);
        // Nothing listening: None, not an error.
        let closed = [(9, Url::parse("http://127.0.0.1:9").unwrap())];
        assert_eq!(pick_endpoint(&http, &closed).await, None);
        assert!(parse_base("ftp://x").is_err());
        assert!(build_http(true, None, 0.0, false).is_err());
    }

    #[test]
    fn hosts() {
        assert_eq!(
            host_for_url("vspc.example.com").unwrap(),
            "vspc.example.com"
        );
        assert_eq!(host_for_url("10.0.0.5").unwrap(), "10.0.0.5");
        assert_eq!(host_for_url("fe80::1").unwrap(), "[fe80::1]");
        assert_eq!(host_for_url("[::1]").unwrap(), "[::1]");
        for bad in [
            "",
            "https://vspc",
            "vspc:1280",
            "vspc/api",
            "user@vspc",
            "a b",
        ] {
            assert!(host_for_url(bad).is_err(), "{bad} accepted");
        }
    }
}
