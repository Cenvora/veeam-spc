//! Failure handling for the VSPC core: logins and refreshes that fail in different ways,
//! concurrent callers, timeouts, version detection against servers that answer badly or
//! not at all, and port discovery. The core owns this behaviour, so these tests cover the
//! Python and Go bindings too.
//!
//! Every operation, and the token grant, lives under `/api/v3` — the API version is
//! declared in the `X-Client-Version` header, never in the path.

use std::time::{Duration, Instant};

use futures::future::join_all;
use serde_json::{Map, Value, json};
use veeam_spc_core::{Client, Config, Error, ProbeOptions, detect_rest_api};
use wiremock::matchers::{body_string_contains, header, method, path};
use wiremock::{Mock, MockServer, ResponseTemplate};

const TOKEN: &str = "/api/v3/token";
const ABOUT: &str = "/api/v3/about";
const COMPANY: &str = "/api/v3/organizations/companies/c1";

/// The API version the tests pin, so `connect` does not have to ask the server.
const PINNED: &str = "3.6.2";
/// The oldest version a client declares while it is still finding out what the server is.
const OLDEST: &str = "3.5.1";

fn cfg(uri: &str, timeout_secs: f64) -> Config {
    Config {
        base_url: uri.to_string(),
        username: "svc_account".to_string(),
        password: "s3cret".to_string(),
        api_key: None,
        api_version: Some(PINNED.to_string()),
        verify_tls: false,
        ca_pem: None,
        timeout_secs,
        follow_redirects: false,
        max_response_bytes: veeam_spc_core::DEFAULT_MAX_RESPONSE_BYTES,
    }
}

/// A client that asks the server which API version its release serves.
fn cfg_detecting(uri: &str, timeout_secs: f64) -> Config {
    Config {
        api_version: None,
        ..cfg(uri, timeout_secs)
    }
}

fn company(uid: &str) -> Map<String, Value> {
    Map::from_iter([("companyUid".to_string(), json!(uid))])
}

fn token_body(access: &str, refresh: &str) -> Value {
    json!({
        "access_token": access,
        "token_type": "bearer",
        "refresh_token": refresh,
        "expires_in": 3600
    })
}

fn probe(timeout_secs: f64) -> ProbeOptions {
    ProbeOptions {
        verify_tls: false,
        ca_pem: None,
        timeout_secs,
    }
}

/// A local port with nothing listening on it.
fn closed_port() -> u16 {
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    listener.local_addr().unwrap().port()
}

/// The first password login succeeds with `t1`/`r1`; later ones are up to the test.
async fn mount_first_login(server: &MockServer) {
    Mock::given(method("POST"))
        .and(path(TOKEN))
        .and(body_string_contains("grant_type=password"))
        .respond_with(ResponseTemplate::new(200).set_body_json(token_body("t1", "r1")))
        .up_to_n_times(1)
        .expect(1)
        .mount(server)
        .await;
}

/// `GET /api/v3/organizations/companies/c1` refuses `t1`, as after a server restart.
async fn mount_t1_revoked(server: &MockServer) {
    Mock::given(method("GET"))
        .and(path(COMPANY))
        .and(header("authorization", "Bearer t1"))
        .respond_with(ResponseTemplate::new(401))
        .mount(server)
        .await;
}

async fn mount_refresh(server: &MockServer, response: ResponseTemplate) {
    Mock::given(method("POST"))
        .and(path(TOKEN))
        .and(body_string_contains("grant_type=refresh_token"))
        .respond_with(response)
        .expect(1)
        .mount(server)
        .await;
}

/// Password logins after the first one hand out `t2`.
async fn mount_second_login(server: &MockServer) {
    Mock::given(method("POST"))
        .and(path(TOKEN))
        .and(body_string_contains("grant_type=password"))
        .respond_with(ResponseTemplate::new(200).set_body_json(token_body("t2", "r2")))
        .expect(1)
        .mount(server)
        .await;
}

async fn mount_t2_works(server: &MockServer) {
    Mock::given(method("GET"))
        .and(path(COMPANY))
        .and(header("authorization", "Bearer t2"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "data": { "uid": "c1" },
            "meta": { "pagingInfo": { "total": 1, "count": 1, "offset": 0 } },
            "errors": []
        })))
        .expect(1)
        .mount(server)
        .await;
}

// ------------------------------------------------------------------- logging in

#[tokio::test]
async fn refused_login_is_an_auth_error_with_the_servers_message() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path(TOKEN))
        .respond_with(ResponseTemplate::new(400).set_body_json(json!({
            "error": "invalid_grant",
            "error_description": "The user name or password is incorrect."
        })))
        .expect(1)
        .mount(&server)
        .await;

    let err = Client::connect(cfg(&server.uri(), 30.0)).await.unwrap_err();
    match err {
        Error::Auth { status, message } => {
            assert_eq!(status, 400);
            assert!(message.contains("password is incorrect"), "{message}");
        }
        other => panic!("expected Auth, got {other:?}"),
    }
}

/// An account with MFA answers the password grant with 200 and an `mfa_token` but no
/// access token: a second, interactive step this client cannot take.
#[tokio::test]
async fn a_login_that_needs_mfa_is_an_auth_error() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path(TOKEN))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "access_token": null,
            "mfa_token": "mfa-1",
            "token_type": "bearer",
            "expires_in": 3600
        })))
        .expect(1)
        .mount(&server)
        .await;

    let err = Client::connect(cfg(&server.uri(), 30.0)).await.unwrap_err();
    match err {
        Error::Auth { status, message } => {
            assert_eq!(status, 200);
            assert!(message.contains("multi-factor"), "{message}");
        }
        other => panic!("expected Auth, got {other:?}"),
    }
}

#[tokio::test]
async fn unreachable_server_is_a_transport_error() {
    let url = format!("http://127.0.0.1:{}", closed_port());
    let err = Client::connect(cfg(&url, 5.0)).await.unwrap_err();
    assert!(matches!(err, Error::Transport(_)), "got {err:?}");
}

#[tokio::test]
async fn timeout_must_be_positive() {
    for bad in [0.0, -1.0, f64::NAN] {
        let err = Client::connect(cfg("http://127.0.0.1:1", bad))
            .await
            .unwrap_err();
        assert!(matches!(err, Error::Config(_)), "{bad}: got {err:?}");
    }
}

/// A queue of calls behind a bad password must not hammer `/token`: while the server is
/// cooling down, the next caller is refused locally instead of sending another grant.
#[tokio::test]
async fn a_failed_login_is_not_retried_immediately() {
    let server = MockServer::start().await;
    mount_first_login(&server).await;
    mount_refresh(&server, ResponseTemplate::new(400)).await;
    Mock::given(method("POST"))
        .and(path(TOKEN))
        .and(body_string_contains("grant_type=password"))
        .respond_with(ResponseTemplate::new(400).set_body_json(json!({
            "error": "invalid_grant",
            "error_description": "The user name or password is incorrect."
        })))
        .expect(1)
        .mount(&server)
        .await;
    mount_t1_revoked(&server).await;

    let client = Client::connect(cfg(&server.uri(), 30.0)).await.unwrap();
    let err = client
        .call("GetCompany", &company("c1"), None)
        .await
        .unwrap_err();
    assert!(
        matches!(err, Error::Auth { status: 400, .. }),
        "got {err:?}"
    );

    // Still cooling down: no second grant reaches the server.
    let err = client
        .call("GetCompany", &company("c1"), None)
        .await
        .unwrap_err();
    match err {
        Error::Api {
            status, message, ..
        } => {
            assert_eq!(status, 429);
            assert!(message.contains("logging in again"), "{message}");
        }
        other => panic!("expected the cooldown refusal, got {other:?}"),
    }
}

// ------------------------------------------------------------------- refreshing

/// A server may answer a dead refresh token with a bare 401; that still means "log in again".
#[tokio::test]
async fn refresh_refused_with_an_empty_body_falls_back_to_the_password() {
    let server = MockServer::start().await;
    mount_first_login(&server).await;
    mount_refresh(&server, ResponseTemplate::new(401)).await;
    mount_second_login(&server).await;
    mount_t1_revoked(&server).await;
    mount_t2_works(&server).await;

    let client = Client::connect(cfg(&server.uri(), 30.0)).await.unwrap();
    let got = client
        .call("GetCompany", &company("c1"), None)
        .await
        .unwrap();
    assert_eq!(got["data"]["uid"], json!("c1"));
}

/// A refresh that fails on the server side is retried with the password, after a pause.
#[tokio::test]
async fn refresh_server_error_falls_back_to_the_password() {
    let server = MockServer::start().await;
    mount_first_login(&server).await;
    mount_refresh(&server, ResponseTemplate::new(500)).await;
    mount_second_login(&server).await;
    mount_t1_revoked(&server).await;
    mount_t2_works(&server).await;

    let client = Client::connect(cfg(&server.uri(), 30.0)).await.unwrap();
    client
        .call("GetCompany", &company("c1"), None)
        .await
        .unwrap();
}

#[tokio::test]
async fn refused_refresh_then_refused_password_is_an_auth_error() {
    let server = MockServer::start().await;
    mount_first_login(&server).await;
    mount_refresh(
        &server,
        ResponseTemplate::new(400).set_body_json(json!({ "message": "Refresh token is invalid" })),
    )
    .await;
    Mock::given(method("POST"))
        .and(path(TOKEN))
        .and(body_string_contains("grant_type=password"))
        .respond_with(
            ResponseTemplate::new(401).set_body_json(json!({ "message": "Password changed" })),
        )
        .expect(1)
        .mount(&server)
        .await;
    mount_t1_revoked(&server).await;

    let client = Client::connect(cfg(&server.uri(), 30.0)).await.unwrap();
    let err = client
        .call("GetCompany", &company("c1"), None)
        .await
        .unwrap_err();
    match err {
        Error::Auth { status, message } => {
            assert_eq!((status, message.as_str()), (401, "Password changed"));
        }
        other => panic!("expected Auth, got {other:?}"),
    }
}

/// A refresh that never answers says nothing about the credentials, so the password is
/// not sent again.
#[tokio::test]
async fn transport_error_during_refresh_does_not_fall_back_to_the_password() {
    let server = MockServer::start().await;
    mount_first_login(&server).await;
    mount_refresh(
        &server,
        ResponseTemplate::new(200)
            .set_body_json(token_body("t2", "r2"))
            .set_delay(Duration::from_secs(5)),
    )
    .await;
    mount_t1_revoked(&server).await;

    let client = Client::connect(cfg(&server.uri(), 0.5)).await.unwrap();
    let err = client
        .call("GetCompany", &company("c1"), None)
        .await
        .unwrap_err();
    assert!(matches!(err, Error::Transport(_)), "got {err:?}");
    // A password fallback would find the one login mock used up (404, an Auth error),
    // so getting the Transport error shows no fallback was tried.
}

/// Many calls that meet the same revoked token refresh it once, not once each.
#[tokio::test]
async fn concurrent_calls_share_one_refresh() {
    let server = MockServer::start().await;
    mount_first_login(&server).await;
    mount_refresh(
        &server,
        ResponseTemplate::new(200).set_body_json(token_body("t2", "r2")),
    )
    .await;
    mount_t1_revoked(&server).await;
    Mock::given(method("GET"))
        .and(path(COMPANY))
        .and(header("authorization", "Bearer t2"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "data": { "uid": "c1" },
            "meta": { "pagingInfo": { "total": 1, "count": 1, "offset": 0 } },
            "errors": []
        })))
        .expect(8)
        .mount(&server)
        .await;

    let client = Client::connect(cfg(&server.uri(), 30.0)).await.unwrap();
    let params = company("c1");
    let results = join_all((0..8).map(|_| client.call("GetCompany", &params, None))).await;
    for result in results {
        assert_eq!(result.unwrap()["data"]["uid"], json!("c1"));
    }
}

// ------------------------------------------------------------------- calls

/// Only a 401 is retried (once, after a refresh). Anything else reaches the caller as
/// it is, with the documented error body, and the operation is sent exactly once.
#[tokio::test]
async fn errors_other_than_401_are_not_retried() {
    let server = MockServer::start().await;
    mount_first_login(&server).await;
    Mock::given(method("GET"))
        .and(path(COMPANY))
        .respond_with(ResponseTemplate::new(500).set_body_json(json!({
            "errors": [{ "message": "Internal server error", "type": "error", "code": 1001 }],
            "meta": { "pagingInfo": { "total": 0, "count": 0, "offset": 0 } }
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = Client::connect(cfg(&server.uri(), 30.0)).await.unwrap();
    let err = client
        .call("GetCompany", &company("c1"), None)
        .await
        .unwrap_err();
    match err {
        Error::Api {
            status,
            code,
            message,
            body,
        } => {
            assert_eq!(
                (status, code.as_str(), message.as_str()),
                (500, "1001", "Internal server error")
            );
            assert_eq!(body.unwrap()["errors"][0]["code"], json!(1001));
        }
        other => panic!("expected Api, got {other:?}"),
    }
}

/// Several errors in one envelope are reported together, in order.
#[tokio::test]
async fn several_errors_are_joined_into_one_message() {
    let server = MockServer::start().await;
    mount_first_login(&server).await;
    Mock::given(method("GET"))
        .and(path(COMPANY))
        .respond_with(ResponseTemplate::new(400).set_body_json(json!({
            "errors": [
                { "message": "Company not found", "type": "error", "code": 1001 },
                { "message": "Agent is not registered", "type": "error", "code": 1002 }
            ]
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = Client::connect(cfg(&server.uri(), 30.0)).await.unwrap();
    let err = client
        .call("GetCompany", &company("c1"), None)
        .await
        .unwrap_err();
    match err {
        Error::Api { code, message, .. } => {
            assert_eq!(code, "1001");
            assert_eq!(message, "Company not found; Agent is not registered");
        }
        other => panic!("expected Api, got {other:?}"),
    }
}

#[tokio::test]
async fn undecodable_response_is_an_error_and_not_retried() {
    let server = MockServer::start().await;
    mount_first_login(&server).await;
    Mock::given(method("GET"))
        .and(path(COMPANY))
        .respond_with(ResponseTemplate::new(200).set_body_string("<html>proxy login</html>"))
        .expect(1)
        .mount(&server)
        .await;

    let client = Client::connect(cfg(&server.uri(), 30.0)).await.unwrap();
    let err = client
        .call("GetCompany", &company("c1"), None)
        .await
        .unwrap_err();
    assert!(matches!(err, Error::Json(_)), "got {err:?}");
}

#[tokio::test]
async fn slow_response_hits_the_timeout() {
    let server = MockServer::start().await;
    mount_first_login(&server).await;
    Mock::given(method("GET"))
        .and(path(COMPANY))
        .respond_with(
            ResponseTemplate::new(200)
                .set_body_json(json!({ "data": { "uid": "c1" } }))
                .set_delay(Duration::from_secs(5)),
        )
        .expect(1)
        .mount(&server)
        .await;

    let client = Client::connect(cfg(&server.uri(), 0.5)).await.unwrap();
    let started = Instant::now();
    let err = client
        .call("GetCompany", &company("c1"), None)
        .await
        .unwrap_err();
    assert!(matches!(err, Error::Transport(_)), "got {err:?}");
    assert!(
        started.elapsed() < Duration::from_secs(3),
        "{:?}",
        started.elapsed()
    );
}

// ------------------------------------------------------------------- api keys

/// An API key is sent as a static bearer: a 401 means the key is wrong or revoked, there
/// is no grant to fall back on, and the call is not retried.
#[tokio::test]
async fn an_api_key_refused_with_401_is_not_retried() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path(COMPANY))
        .and(header("authorization", "Bearer key"))
        .respond_with(ResponseTemplate::new(401).set_body_json(json!({
            "errors": [{ "message": "Invalid API key", "type": "error", "code": 1001 }]
        })))
        .expect(1)
        .mount(&server)
        .await;

    let mut config = cfg(&server.uri(), 30.0);
    config.api_key = Some("key".to_string());
    let client = Client::connect(config).await.unwrap();
    let err = client
        .call("GetCompany", &company("c1"), None)
        .await
        .unwrap_err();
    match err {
        Error::Auth { status, message } => {
            assert_eq!(status, 401);
            assert_eq!(message, "Invalid API key");
        }
        other => panic!("expected Auth, got {other:?}"),
    }
    // No `/token` post was made: the key needs no grant.
    let requests = server.received_requests().await.unwrap();
    assert!(
        requests.iter().all(|r| r.url.path() != TOKEN),
        "logged in with an API key"
    );
}

// ------------------------------------------------------------------- version detection

/// Without a pinned `api_version` the client logs in declaring the oldest version it
/// knows, reads the server's release from `/about`, and speaks the API that release
/// serves from then on.
#[tokio::test]
async fn version_detection_reads_the_server_release_from_about() {
    let server = MockServer::start().await;
    mount_first_login(&server).await;
    Mock::given(method("GET"))
        .and(path(ABOUT))
        .and(header("X-Client-Version", OLDEST))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "data": { "serverVersion": "9.2.0.32907" },
            "meta": { "pagingInfo": { "total": 1, "count": 1, "offset": 0 } },
            "errors": []
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = Client::connect(cfg_detecting(&server.uri(), 30.0))
        .await
        .unwrap();
    assert_eq!(client.api_version().to_string(), "3.6.2");
}

/// A release older than the oldest one this SDK knows is refused, not guessed at.
#[tokio::test]
async fn a_server_older_than_the_oldest_supported_release_is_refused() {
    let server = MockServer::start().await;
    mount_first_login(&server).await;
    Mock::given(method("GET"))
        .and(path(ABOUT))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "data": { "serverVersion": "8.0.1.1234" }
        })))
        .expect(1)
        .mount(&server)
        .await;

    let err = Client::connect(cfg_detecting(&server.uri(), 30.0))
        .await
        .unwrap_err();
    match err {
        Error::VersionDetection(message) => assert!(message.contains("8.0"), "{message}"),
        other => panic!("expected VersionDetection, got {other:?}"),
    }
}

/// `/about` that carries no release is a detection failure, not a silent default.
#[tokio::test]
async fn an_about_without_a_server_version_is_a_detection_failure() {
    let server = MockServer::start().await;
    mount_first_login(&server).await;
    Mock::given(method("GET"))
        .and(path(ABOUT))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({ "data": {} })))
        .expect(1)
        .mount(&server)
        .await;

    let err = Client::connect(cfg_detecting(&server.uri(), 30.0))
        .await
        .unwrap_err();
    assert!(matches!(err, Error::VersionDetection(_)), "got {err:?}");
}

// ------------------------------------------------------------------- discovery

/// Detection probes `https://host:port`, so a plain-HTTP mock server cannot stand in for
/// one; only the "nothing answers" cases are reachable through the public API.
#[tokio::test]
async fn detect_rest_api_returns_none_when_no_port_answers() {
    let ports = [closed_port(), closed_port()];
    let found = detect_rest_api("127.0.0.1", &ports, &probe(5.0))
        .await
        .unwrap();
    assert_eq!(found, None);
}

/// An unresolvable host is not an error: detection is best-effort and gives `None`.
#[tokio::test]
async fn detect_rest_api_returns_none_when_the_host_does_not_answer() {
    // `.invalid` never resolves, so every probe fails; an empty port list means
    // DEFAULT_PORTS, which is the same answer.
    let found = detect_rest_api("vspc.invalid", &[], &probe(2.0))
        .await
        .unwrap();
    assert_eq!(found, None);
}

#[tokio::test]
async fn detect_rest_api_rejects_a_host_with_a_scheme_or_port() {
    let err = detect_rest_api("https://vspc.example.com:1280", &[1280], &probe(1.0))
        .await
        .unwrap_err();
    assert!(matches!(err, Error::Config(_)), "got {err:?}");
}

/// Redirects are refused by default: the target must never see a request.
#[tokio::test]
async fn redirects_are_not_followed_by_default() {
    let target = MockServer::start().await;
    Mock::given(method("GET"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({ "data": {} })))
        .expect(0)
        .mount(&target)
        .await;
    let front = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path(ABOUT))
        .respond_with(
            ResponseTemplate::new(302)
                .insert_header("location", format!("{}/internal", target.uri())),
        )
        .mount(&front)
        .await;
    let config = Config {
        api_key: Some("k".to_string()),
        ..cfg(&front.uri(), 5.0)
    };
    let client = Client::connect(config).await.unwrap();
    let err = client
        .call("GetAboutInformation", &Map::new(), None)
        .await
        .unwrap_err();
    assert!(matches!(err, Error::Api { status: 302, .. }), "got {err:?}");
}

/// A response over the limit fails fast instead of being buffered.
#[tokio::test]
async fn oversized_responses_are_refused() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path(ABOUT))
        .respond_with(ResponseTemplate::new(200).set_body_string("x".repeat(4096)))
        .mount(&server)
        .await;
    let config = Config {
        api_key: Some("k".to_string()),
        max_response_bytes: 1024,
        ..cfg(&server.uri(), 5.0)
    };
    let client = Client::connect(config).await.unwrap();
    let err = client
        .call("GetAboutInformation", &Map::new(), None)
        .await
        .unwrap_err();
    assert!(matches!(err, Error::TooLarge(1024)), "got {err:?}");
}

/// Zero lifts the limit.
#[tokio::test]
async fn zero_max_response_bytes_means_no_limit() {
    let server = MockServer::start().await;
    let big = json!({ "data": { "pad": "x".repeat(4096) } });
    Mock::given(method("GET"))
        .and(path(ABOUT))
        .respond_with(ResponseTemplate::new(200).set_body_json(big))
        .mount(&server)
        .await;
    let config = Config {
        api_key: Some("k".to_string()),
        max_response_bytes: 0,
        ..cfg(&server.uri(), 5.0)
    };
    let client = Client::connect(config).await.unwrap();
    client
        .call("GetAboutInformation", &Map::new(), None)
        .await
        .unwrap();
}
